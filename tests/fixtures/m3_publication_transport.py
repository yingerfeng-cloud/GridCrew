"""Direct synthetic service algorithm/SQLite port, with no real HTTP claim."""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_testing.m3_documents import DocumentStore
from gridcrew_testing.m3_publications import PublicationStore
from gridcrew_tool_gateway.document_publications import PublicationOutcomeUnknown


class ServiceTransportDouble:
    def __init__(self, path: Path) -> None:
        self.service = PublicationStore(DocumentStore(path, create=True))
        self.phases: list[str] = []
        self.fail_after_write = False
        self.after_write: Any = None
        self.write_response: tuple[bytes, datetime] | None = None

    async def __call__(
        self, permit: Any, credential: str, method: str, path: str, **kwargs: Any
    ) -> tuple[int, bytes, datetime]:
        assert credential == "fixture-only"
        if path.endswith("/preview"):
            phase = "preview"
            status, body = self.service.preview(
                path.split("/")[-2], kwargs["headers"]["X-GridCrew-Publication-Intent"]
            )
        elif method == "GET":
            phase = "lookup"
            status, body = self.service.lookup(
                path.split("/")[-1], kwargs["headers"]["X-GridCrew-Intent-Checksum"]
            )
        else:
            phase = "write"
            status, body = self.service.write(path.split("/")[-1], kwargs["content"])
        self.phases.append(phase)
        raw, observed = assembly_bytes(body), datetime.now(UTC)
        if phase == "write":
            self.write_response = raw, observed
            if self.after_write is not None:
                self.after_write()
            if self.fail_after_write:
                raise PublicationOutcomeUnknown("synthetic.committed_response_lost")
        assert status in {200, 404}, body
        return status, raw, observed
