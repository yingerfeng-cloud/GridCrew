"""Replay original owned EOF records before archiving only Run-scoped output bytes.

The caller is the protected, source-pinned sealing producer. Private whole-epoch
bytes stay its local source basis and MUST NOT be uploaded into a Run workspace.
This verifier establishes byte facts, never native provenance or a privacy pass.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any


def _sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


@dataclass(frozen=True, slots=True)
class SealedProcessOutput:
    epoch: str
    identity: Mapping[str, object]
    opening: Mapping[str, object]
    closing: Mapping[str, object]
    stdout: bytes
    stderr: bytes
    originals_checksum: str
    unavailable_codes: tuple[str, ...]


def replay_process_eof(
    records: Sequence[tuple[str, Mapping[str, Any], bytes]],
) -> SealedProcessOutput:
    """Replay native markers, physical chunks, body chunks and actual EOF originals.

    `records` comes from the server-selected protected original collector, never
    an HTTP JSON body or caller path. Startup/native exit/global0 provenance is
    supplied independently by the controlled launcher and final aggregate.
    """
    if not 1 <= len(records) <= 33024:
        raise ValueError("Bounded complete original process records required")
    beginnings = [row for kind, row, _ in records if kind == "run_opening"]
    endings = [row for kind, row, _ in records if kind == "run_closing"]
    epochs = [row for kind, row, _ in records if kind == "process_opening"]
    if len(beginnings) != 1 or len(endings) != 1 or len(epochs) != 1:
        raise ValueError("Exactly one actual process/Run opening and closing required")
    opening, closing, startup = beginnings[0], endings[0], epochs[0]
    epoch = startup["epoch"]
    if any(row.get("epoch") != epoch for _, row, _ in records):
        raise ValueError("Another process epoch occurs in the original source")
    if (
        closing.get("epoch") != epoch
        or closing.get("identity") != startup.get("identity")
        or {k: v for k, v in closing["opening"].items() if k != "epoch"}
        != {k: v for k, v in opening.items() if k != "epoch"}
    ):
        raise ValueError("Original process or Run identities differ")
    gaps = set(closing.get("gaps", ()))
    bodies = {}
    for name in ("stdout", "stderr"):
        physical = [
            (row, raw)
            for kind, row, raw in records
            if kind == "output_chunk" and row.get("stream") == name
        ]
        cursor = 0
        full = []
        for sequence, (row, raw) in enumerate(physical, 1):
            if (
                not isinstance(raw, bytes)
                or len(raw) > 65536
                or row.get("sequence") != sequence
                or row.get("start_offset") != cursor
                or row.get("end_offset") != cursor + len(raw)
                or row.get("bytes") != len(raw)
                or row.get("sha256") != _sha(raw)
            ):
                raise ValueError("Actual physical output bytes/cursors differ")
            cursor += len(raw)
            if cursor > 67108864:
                raise ValueError("Original stream exceeds its fixed profile")
            full.append(raw)
        physical_bytes = b"".join(full)
        stream = closing["streams"][name]
        eof = [
            row for kind, row, _ in records if kind == "stream_eof" and row.get("stream") == name
        ]
        if len(eof) != 1 or eof[0].get("offset") != cursor or eof[0].get("at") != stream["eof_at"]:
            raise ValueError("Actual end-of-file original is missing or differs")
        barrier = opening["barriers"][name]
        intents = [
            (row, raw)
            for kind, row, raw in records
            if kind == "barrier_intent"
            and row.get("stream") == name
            and row.get("marker_sha256") == barrier["marker_sha256"]
        ]
        acks = [
            row
            for kind, row, _ in records
            if kind == "barrier_ack"
            and row.get("stream") == name
            and row.get("marker_sha256") == barrier["marker_sha256"]
        ]
        if len(intents) != 1 or len(acks) != 1:
            raise ValueError("Original physical marker intent and acknowledgement required")
        _, marker = intents[0]
        start = barrier["after_marker_offset"]
        if (
            _sha(marker) != barrier["marker_sha256"]
            or len(marker) != barrier["marker_bytes"]
            or physical_bytes[barrier["marker_start_offset"] : start] != marker
            or {k: v for k, v in acks[0].items() if k != "epoch"} != barrier
        ):
            raise ValueError("Original physical marker bytes differ")
        scoped = [
            (row, raw)
            for kind, row, raw in records
            if kind == "run_body_chunk" and row.get("stream") == name
        ]
        body_cursor = 0
        body_parts = []
        for sequence, (row, raw) in enumerate(scoped, 1):
            if (
                row.get("sequence") != sequence
                or row.get("start_offset") != body_cursor
                or row.get("end_offset") != body_cursor + len(raw)
                or row.get("source_start_offset") != start + body_cursor
                or row.get("source_end_offset") != start + body_cursor + len(raw)
                or row.get("bytes") != len(raw)
                or row.get("sha256") != _sha(raw)
                or physical_bytes[start + body_cursor : start + body_cursor + len(raw)] != raw
                or any(
                    row.get(k) != opening.get(k)
                    for k in ("run_id", "plan_checksum", "scope_checksum")
                )
            ):
                raise ValueError("Run body bytes differ from their actual physical source")
            body_parts.append(raw)
            body_cursor += len(raw)
        checkpoint = closing["closing_checkpoint"][name]
        if (
            start != stream["start_offset"]
            or cursor != stream["end_offset"]
            or body_cursor != cursor - start
            or body_cursor != stream["body_bytes"]
            or body_cursor != stream["body_archived_bytes"]
            or cursor != stream["archived_bytes"]
            or stream["discarded_bytes"]
            or checkpoint["pending_sink"]
            or checkpoint["discarded_bytes"]
            or checkpoint["read_offset"] != cursor
            or checkpoint["archived_offset"] != cursor
        ):
            raise ValueError("Run body, physical EOF and final archived cursors differ")
        bodies[name] = b"".join(body_parts)
    digest = hashlib.sha256()
    for kind, row, raw in records:
        header = json.dumps(
            [kind, dict(row), len(raw), _sha(raw)],
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
        ).encode()
        digest.update(len(header).to_bytes(8, "big"))
        digest.update(header)
    return SealedProcessOutput(
        epoch,
        startup["identity"],
        opening,
        closing,
        bodies["stdout"],
        bodies["stderr"],
        digest.hexdigest(),
        tuple(sorted(gaps)),
    )
