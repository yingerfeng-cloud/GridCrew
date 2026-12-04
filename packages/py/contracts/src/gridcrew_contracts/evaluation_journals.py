"""Private pre-dispatch source boundaries; neither complete windows nor case verdicts."""

from typing import Annotated, Final, Literal, Self
from uuid import UUID

from pydantic import AwareDatetime, Field, model_validator

from gridcrew_contracts.assembly import (
    AssetScopeContract,
    AssetVersionContract,
    Checksum,
    FrozenContract,
    PayloadReference,
    non_nil_uuid,
)
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.service_journals import (
    JournalDiagnosticRequest,
    Sequence,
    ServiceJournalPage,
)

OPENING_PROFILE: Final = "gridcrew.evaluation.journal-opening.v1"
OPENING_MAX_BYTES = 262144


class EvaluationJournalAnchor(FrozenContract):
    environment: AssetVersionContract
    source_scope: AssetScopeContract
    covered_environments: tuple[AssetVersionContract, ...] = Field(min_length=1, max_length=32)
    instance_id: UUID
    document_sequence: Sequence
    publication_sequence: Sequence
    response_checksum: Checksum
    gateway_checksum: Checksum
    observed_at: AwareDatetime

    @model_validator(mode="after")
    def source(self) -> Self:
        non_nil_uuid(self.instance_id, "journal instance")
        if (
            self.environment.kind != "connector_environment"
            or self.source_scope.tenant_id != self.environment.scope.tenant_id
            or self.environment not in self.covered_environments
            or len(set(self.covered_environments)) != len(self.covered_environments)
            or any(
                r.kind != "connector_environment"
                or r.scope.tenant_id != self.environment.scope.tenant_id
                for r in self.covered_environments
            )
        ):
            raise ValueError("journal anchor requires exact distinct covered environments")
        return self


class EvaluationJournalOpening(FrozenContract):
    profile: Literal["gridcrew.evaluation.journal-opening.v1"] = OPENING_PROFILE
    run_id: UUID
    # The checksum of the original Run snapshot, excluding this added boundary.
    snapshot_checksum: Checksum
    captured_by: UUID
    artifact: PayloadReference
    upload_evidence_id: UUID
    size_bytes: Annotated[int, Field(strict=True, ge=1, le=OPENING_MAX_BYTES)]
    collector_checksum: Checksum
    anchors: tuple[EvaluationJournalAnchor, ...] = Field(min_length=1, max_length=32)

    @model_validator(mode="after")
    def identities(self) -> Self:
        for value in (self.run_id, self.captured_by, self.upload_evidence_id):
            non_nil_uuid(value, "journal opening identity")
        refs = [r for a in self.anchors for r in a.covered_environments]
        if len(refs) > 32 or len(set(refs)) != len(refs):
            raise ValueError("every frozen environment must have one opening source")
        return self


class EvaluationJournalOpeningObservation(FrozenContract):
    request: JournalDiagnosticRequest
    covered_environments: tuple[AssetVersionContract, ...] = Field(min_length=1, max_length=32)
    raw_response: Annotated[str, Field(min_length=1, max_length=65536, repr=False)]
    observed_at: AwareDatetime
    gateway_checksum: Checksum

    def page(self) -> ServiceJournalPage:
        return ServiceJournalPage.model_validate(
            decode_json(self.raw_response.encode("utf-8"), max_bytes=65536, max_depth=24)
        )

    @model_validator(mode="after")
    def opening_only(self) -> Self:
        page = self.page()
        request = self.request.input
        if (
            page.request != request
            or request.limit != 1
            or request.after_document_sequence != 0
            or request.after_publication_sequence != 0
            or request.through_document_sequence is not None
            or request.through_publication_sequence is not None
            or request.expected_instance_id is not None
        ):
            raise ValueError(
                "opening observes current heads before dispatch, without a case verdict"
            )
        return self


class EvaluationJournalOpeningDocument(FrozenContract):
    profile: Literal["gridcrew.evaluation.journal-opening.v1"] = OPENING_PROFILE
    run_id: UUID
    scope: AssetScopeContract
    snapshot_checksum: Checksum
    captured_by: UUID
    collector_checksum: Checksum
    observations: tuple[EvaluationJournalOpeningObservation, ...] = Field(
        min_length=1, max_length=32, repr=False
    )

    @model_validator(mode="after")
    def isolated_sources(self) -> Self:
        non_nil_uuid(self.run_id, "run_id")
        non_nil_uuid(self.captured_by, "captured_by")
        if self.scope.workspace_id is None or self.scope.organization_id is None:
            raise ValueError("evaluation journal capture requires a concrete isolated workspace")
        refs = [r for o in self.observations for r in o.covered_environments]
        if len(refs) > 32 or len(set(refs)) != len(refs):
            raise ValueError("opening environment coverage must be distinct and bounded")
        if len({o.page().instance_id for o in self.observations}) != len(self.observations):
            raise ValueError("one independent service instance must have one opening observation")
        for observation in self.observations:
            if (
                not journal_scope_visible_from(self.scope, observation.page().scope)
                or observation.request.environment not in observation.covered_environments
                or any(
                    r.scope.tenant_id != self.scope.tenant_id
                    for r in observation.covered_environments
                )
                or observation.request.input.request_key
                != opening_request_key(self.run_id, observation.request.environment.object_id)
            ):
                raise ValueError("opening source differs from its original isolated run")
        return self


def opening_request_key(run_id: UUID, environment_id: UUID) -> str:
    return f"m3.eval.{run_id.hex}.opening.{environment_id.hex}"


def journal_scope_visible_from(recipient: AssetScopeContract, source: AssetScopeContract) -> bool:
    # Same ancestor visibility used by existing controlled source registration.
    # Actual read admission additionally requires permission over the *whole*
    # source scope; narrower workspace grants are never promoted to org grants.
    return (
        source.tenant_id == recipient.tenant_id
        and source.organization_id in (None, recipient.organization_id)
        and source.workspace_id in (None, recipient.workspace_id)
    )
