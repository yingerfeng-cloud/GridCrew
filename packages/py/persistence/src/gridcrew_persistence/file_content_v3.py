"""Independent V3 reconstruction from pinned bytes; no Tool call or cached permission."""

import hashlib

from gridcrew_application import InvalidMutation
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.file_inspection_v3 import inspect_file_bytes_v3
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.file_inspection_v3 import FileInspectionInputV3, FileInspectionOutputV3


class RecordedFileToolV3:
    def __init__(self, parameters: FrozenContract, output: FrozenContract) -> None:
        self.parameters, self.output, self.calls = parameters, output, 0

    async def inspect_file(self, request: FileInspectionInputV3) -> FileInspectionOutputV3:
        if (
            request != self.parameters
            or type(self.output) is not FileInspectionOutputV3
            or self.calls
        ):
            raise InvalidMutation("File Skill V3 requires its one exact V3 Tool result")
        self.calls += 1
        return self.output


def recheck_file_output_v3(
    request: FileInspectionInputV3, raw: ArtifactDownload, output: FileInspectionOutputV3
) -> FileInspectionOutputV3:
    if (
        raw.media_type != request.expected_media_type
        or raw.size_bytes != request.expected_size_bytes
        or len(raw.content) != request.expected_size_bytes
        or raw.checksum != request.artifact.checksum
        or hashlib.sha256(raw.content).hexdigest() != request.artifact.checksum
    ):
        raise InvalidMutation("V3 File source bytes differ from their immutable input")
    actual = inspect_file_bytes_v3(request, raw.content)
    checked = FileInspectionOutputV3.model_validate_json(output.model_dump_json(), strict=True)
    if checked != actual:
        raise InvalidMutation("V3 File result facts or metadata differ from actual source bytes")
    return actual
