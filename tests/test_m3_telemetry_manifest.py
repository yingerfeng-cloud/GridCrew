"""Full-size telemetry metadata boundaries; generated rows are software fixtures."""

import base64
import json
import os
from pathlib import Path
from uuid import uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_worker_agent import evaluation_privacy_sealing as sealing

from scripts import m3_local_otlp as module
from scripts.m3_database_support import read_private


def owned(path: Path, raw: bytes) -> None:
    path.write_bytes(raw)
    path.chmod(0o600)


def test_full_receiver_capacity_survives_both_metadata_read_and_journal_replay(
    tmp_path: Path,
) -> None:
    tmp_path.chmod(0o700)
    receiver = module.Receiver(tmp_path, "a" * 64, str(uuid4()))
    # Exercise the real closing serializer at its existing maximum row count.
    # No RPCs or trace bodies are fabricated as real telemetry in this test.
    receiver.rows = [
        {
            "sequence": number,
            "kind": "metrics",
            "file": f"{number:06d}-metrics-{'a' * 64}.pb",
            "bytes": 2,
            "sha256": "a" * 64,
            "received_at": "2026-11-04T00:00:00.000000+00:00",
        }
        for number in range(1, module.MAX_CAPTURE_BATCHES + 1)
    ]
    receiver.bytes = 2 * module.MAX_CAPTURE_BATCHES
    receiver.close()
    path = tmp_path / "receiver.json"
    raw = path.read_bytes()
    assert 4 * 1024 * 1024 < len(raw) < module.MAX_RECEIVER_MANIFEST_BYTES
    # Ordinary execution/configuration inputs keep their original smaller bound.
    with pytest.raises(ValueError, match="execution inputs"):
        read_private(path)
    value = module.read_receiver_manifest(path)
    assert len(value["batches"]) == module.MAX_CAPTURE_BATCHES
    assert value["batches"][0]["sequence"] == 1
    assert value["batches"][-1]["sequence"] == module.MAX_CAPTURE_BATCHES
    assert value["receiver_closed"] and value["receiver_drained"]
    assert value["failed_requests"] == value["rejected_requests"] == 0

    journal = tmp_path / "business.jsonl"
    encoded = (
        json.dumps(
            {
                "family": "otlp",
                "kind": "otlp_receiver",
                "payload": {},
                "raw_base64": base64.b64encode(raw).decode(),
            }
        ).encode()
        + b"\n"
    )
    assert 8 * 1024 * 1024 < len(encoded) < sealing.NATIVE_JOURNAL_RECORD_MAX_BYTES
    owned(journal, encoded)
    assert sealing.read_native_journal(journal) == (("otlp_receiver", {}, raw),)


@pytest.mark.parametrize("unsafe", ["mode", "symlink", "hardlink", "oversize"])
def test_large_manifest_reader_retains_file_ownership_and_size_guards(
    tmp_path: Path, unsafe: str
) -> None:
    path = tmp_path / "receiver.json"
    owned(path, b"{}")
    if unsafe == "mode":
        path.chmod(0o640)
    elif unsafe == "symlink":
        path.rename(tmp_path / "original.json")
        path.symlink_to(tmp_path / "original.json")
    elif unsafe == "hardlink":
        os.link(path, tmp_path / "other.json")
    else:
        with path.open("r+b") as stream:
            stream.truncate(module.MAX_RECEIVER_MANIFEST_BYTES + 1)
    with pytest.raises(ValueError, match="manifest"):
        module.read_receiver_manifest(path)


@pytest.mark.parametrize("raw", [b'{"batches":[],"batches":[]}', b"[]"])
def test_manifest_rejects_duplicate_members_and_non_object_documents(
    tmp_path: Path, raw: bytes
) -> None:
    path = tmp_path / "receiver.json"
    owned(path, raw)
    with pytest.raises(ValueError, match="manifest"):
        module.read_receiver_manifest(path)


def test_native_record_bound_still_rejects_oversize_without_partial_acceptance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(sealing, "NATIVE_JOURNAL_RECORD_MAX_BYTES", 128)
    path = tmp_path / "business.jsonl"
    owned(path, b" " * 129 + b"\n")
    with pytest.raises(InvalidMutation, match="fixed bound"):
        sealing.read_native_journal(path)
