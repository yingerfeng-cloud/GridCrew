"""Independent reconstruction from pinned Artifact bytes, without invoking the Tool."""

import hashlib

from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.file_inspection_v2 import FileInspectionOutputV2
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.platform_skills import FileInspectionInput


class RecordedFileToolV2:
    """One exact already-published V2 Tool result; no I/O capability."""

    def __init__(self, parameters: FrozenContract, output: FrozenContract) -> None:
        self.parameters, self.output, self.calls = parameters, output, 0

    async def inspect_file(self, request: FileInspectionInput) -> FileInspectionOutputV2:
        if (
            request != self.parameters
            or type(self.output) is not FileInspectionOutputV2
            or self.calls
        ):
            raise InvalidMutation("File Skill V2 requires its one exact V2 Tool result")
        self.calls += 1
        return self.output


def recheck_file_output_v2(
    request: FileInspectionInput, raw: ArtifactDownload, output: FileInspectionOutputV2
) -> FileInspectionOutputV2:
    """No claimed count is read from source fields or supplied by the producer."""
    if (
        raw.media_type != request.expected_media_type
        or raw.size_bytes != request.expected_size_bytes
        or len(raw.content) != request.expected_size_bytes
        or raw.checksum != request.artifact.checksum
        or hashlib.sha256(raw.content).hexdigest() != request.artifact.checksum
    ):
        raise InvalidMutation("V2 File source bytes differ from their immutable input")
    text = raw.content.decode("utf-8", errors="strict")
    count = None
    if request.expected_media_type == "application/json":
        value = decode_json(raw.content, max_bytes=65536)
        if isinstance(value, list):
            count = len(value)
        elif isinstance(value, dict):
            records = value.get("records")
            if isinstance(records, list):
                count = len(records)
    actual = FileInspectionOutputV2(
        artifact=request.artifact,
        media_type=request.expected_media_type,
        size_bytes=len(raw.content),
        character_count=len(text),
        line_count=max(1, len(text.splitlines())),
        json_valid=True if request.expected_media_type == "application/json" else None,
        record_count=count,
    )
    checked = FileInspectionOutputV2.model_validate(output.model_dump())
    if checked != actual:
        raise InvalidMutation(
            "V2 File result count or metadata differs from its actual source bytes"
        )
    return actual
