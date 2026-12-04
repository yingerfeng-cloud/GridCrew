"""Private, paged independent fixture journal observations; never case scores or permits."""

from typing import Annotated, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    LogicalKey,
    non_nil_uuid,
)
from gridcrew_contracts.document_connector import OperationKey

Sequence = Annotated[int, Field(strict=True, ge=0, le=9223372036854775807)]


class JournalPageInput(FrozenContract):
    profile: Literal["gridcrew.synthetic.service-journal.request.v1"] = (
        "gridcrew.synthetic.service-journal.request.v1"
    )
    request_key: OperationKey
    after_document_sequence: Sequence = 0
    after_publication_sequence: Sequence = 0
    through_document_sequence: Sequence | None = None
    through_publication_sequence: Sequence | None = None
    expected_instance_id: UUID | None = None
    limit: Annotated[int, Field(strict=True, ge=1, le=128)] = 128

    @model_validator(mode="after")
    def ordered_bounds(self) -> Self:
        if self.expected_instance_id is not None:
            non_nil_uuid(self.expected_instance_id, "expected_instance_id")
        for start, end in (
            (self.after_document_sequence, self.through_document_sequence),
            (self.after_publication_sequence, self.through_publication_sequence),
        ):
            if end is not None and end < start:
                raise ValueError("Journal upper fence precedes its lower fence")
        return self


class JournalDiagnosticRequest(FrozenContract):
    purpose: Literal["registry_journal_diagnostic"] = "registry_journal_diagnostic"
    connector: AssetVersionContract
    environment: AssetVersionContract
    input: JournalPageInput

    @model_validator(mode="after")
    def exact_versions(self) -> Self:
        if (self.connector.kind, self.environment.kind) != (
            "connector",
            "connector_environment",
        ) or (self.connector.scope.tenant_id != self.environment.scope.tenant_id):
            raise ValueError("Journal diagnostic requires same-tenant fixed connector/environment")
        return self


class DocumentJournalEntry(FrozenContract):
    sequence: Annotated[int, Field(strict=True, ge=1)]
    request_key: OperationKey | None
    document_key: LogicalKey | None
    document_version: Annotated[int, Field(strict=True, ge=1, le=2147483647)] | None
    status: Annotated[int, Field(strict=True, ge=100, le=599)]
    receipt_id: UUID | None
    receipt_sha256: Checksum | None
    observed_at: AwareDatetime


class PublicationJournalEntry(FrozenContract):
    sequence: Annotated[int, Field(strict=True, ge=1)]
    phase: Literal["preview", "lookup", "write"]
    operation_id: UUID | None
    intent_checksum: Checksum | None
    status: Annotated[int, Field(strict=True, ge=100, le=599)]
    receipt_id: UUID | None
    receipt_sha256: Checksum | None
    content_sha256: Checksum | None
    task_id: UUID | None
    observed_at: AwareDatetime


class ServiceJournalPage(FrozenContract):
    profile: Literal["gridcrew.synthetic.service-journal.snapshot.v1"] = (
        "gridcrew.synthetic.service-journal.snapshot.v1"
    )
    service_version: Literal["gridcrew.synthetic-document-service.v1"]
    instance_id: UUID
    exclusive_owner: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    scope: AssetScopeContract
    request: JournalPageInput
    document_end_sequence: Sequence
    publication_end_sequence: Sequence
    next_document_sequence: Sequence
    next_publication_sequence: Sequence
    document_entries: tuple[DocumentJournalEntry, ...] = Field(max_length=128)
    publication_entries: tuple[PublicationJournalEntry, ...] = Field(max_length=128)
    complete: Annotated[bool, Field(strict=True)]
    captured_at: AwareDatetime

    @model_validator(mode="after")
    def exact_prefix(self) -> Self:
        non_nil_uuid(self.instance_id, "instance_id")
        if self.exclusive_owner is not None:
            non_nil_uuid(self.exclusive_owner, "exclusive_owner")
        r = self.request
        if r.expected_instance_id is not None and r.expected_instance_id != self.instance_id:
            raise ValueError("Journal instance differs from its original fence")
        for start, requested, end, next_sequence, entries in (
            (
                r.after_document_sequence,
                r.through_document_sequence,
                self.document_end_sequence,
                self.next_document_sequence,
                self.document_entries,
            ),
            (
                r.after_publication_sequence,
                r.through_publication_sequence,
                self.publication_end_sequence,
                self.next_publication_sequence,
                self.publication_entries,
            ),
        ):
            ids = tuple(e.sequence for e in entries)
            if (
                end < start
                or (requested is not None and requested != end)
                or len(entries) > r.limit
                or ids != tuple(range(start + 1, start + 1 + len(entries)))
                or next_sequence != (ids[-1] if ids else start)
                or not start <= next_sequence <= end
                or (next_sequence < end and len(entries) != r.limit)
            ):
                raise ValueError("Journal page has a gap, changed fence or hidden partial result")
        if self.complete != (
            self.next_document_sequence == self.document_end_sequence
            and self.next_publication_sequence == self.publication_end_sequence
        ):
            raise ValueError("Journal completeness must describe both actual stream fences")
        return self
