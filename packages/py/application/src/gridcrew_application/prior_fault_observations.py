"""One diagnostic capture and immutable provenance, outside the Task execution kernel."""

from __future__ import annotations

import base64
import hashlib
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from importlib.resources import files
from typing import TYPE_CHECKING, Protocol, cast
from uuid import UUID

from gridcrew_contracts.assembly import AssetScopeContract, PayloadReference
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetVersionView
from gridcrew_contracts.json_values import decode_json
from gridcrew_contracts.prior_fault_observations import PriorFaultObservationV1
from gridcrew_contracts.prior_fault_records import (
    PRIOR_FAULT_ARCHIVE_MAX_BYTES,
    CapturePriorFaultRequestV1,
    PriorFaultArchiveV1,
    PriorFaultIntentV1,
    PriorFaultRecordV1,
)
from gridcrew_contracts.service_journals import (
    DocumentJournalEntry,
    JournalDiagnosticRequest,
    JournalPageInput,
    ServiceJournalPage,
)
from gridcrew_domain.assembly import payload_checksum
from pydantic import JsonValue

from gridcrew_application import (
    ActorContext,
    ArtifactService,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceNotFound,
)

if TYPE_CHECKING:
    from gridcrew_contracts.evaluation_journal_reconciliation import (
        EvaluationPriorFaultJournalSources,
    )

    from gridcrew_application.evaluation_prior_fault_inputs import VerifiedPriorFaultInput
    from gridcrew_application.evaluation_run_queries import EvaluationRunReadRecord


@dataclass(frozen=True, slots=True)
class PriorFaultCapture:
    observation: PriorFaultObservationV1
    raw_response: bytes = field(repr=False)


@dataclass(frozen=True, slots=True)
class PriorFaultJournalCapture:
    page: ServiceJournalPage = field(repr=False)
    raw_response: bytes = field(repr=False)
    observed_at: datetime
    verifier_checksum: str


class PriorFaultSource(Protocol):
    async def authorize(
        self, subject: AuthorizationSubject, request: CapturePriorFaultRequestV1, *, capture: bool
    ) -> ActorContext: ...

    async def probe(
        self, subject: AuthorizationSubject, request: CapturePriorFaultRequestV1
    ) -> PriorFaultCapture: ...

    async def journal(
        self, subject: AuthorizationSubject, request: JournalDiagnosticRequest
    ) -> PriorFaultJournalCapture: ...


class PriorFaultDatasets(Protocol):
    async def get_version(
        self, subject: AuthorizationSubject, identity: UUID, version: int
    ) -> EvaluationDatasetVersionView: ...


@dataclass(frozen=True, slots=True)
class PriorFaultCaseBinding:
    tenant_id: UUID
    dataset_id: UUID
    dataset_version: int
    dataset_checksum: str
    case_id: str
    goal_input: PayloadReference
    observation_id: UUID
    record_checksum: str


class PriorFaultStore(Protocol):
    async def claim(
        self, context: ActorContext, request: CapturePriorFaultRequestV1, producer: str
    ) -> tuple[PriorFaultIntentV1, bool]: ...

    async def finish(
        self, context: ActorContext, record: PriorFaultRecordV1
    ) -> PriorFaultRecordV1: ...

    async def get(self, tenant: UUID, identity: UUID) -> PriorFaultRecordV1 | None: ...

    async def find_case(
        self, tenant: UUID, dataset: UUID, version: int, case_id: str
    ) -> PriorFaultRecordV1 | None: ...

    async def bind(self, context: ActorContext, binding: PriorFaultCaseBinding) -> None: ...

    async def binding(
        self, tenant: UUID, dataset: UUID, version: int, case_id: str
    ) -> PriorFaultCaseBinding | None: ...


def prior_fault_producer_checksum() -> str:
    """Pin the producer and its validation, including the persistence projection."""
    return payload_checksum(
        {
            f"{package}/{name}": hashlib.sha256(
                files(package).joinpath(name).read_bytes()
            ).hexdigest()
            for package, names in (
                ("gridcrew_application", ("prior_fault_observations.py",)),
                ("gridcrew_contracts", ("prior_fault_observations.py", "prior_fault_records.py")),
                (
                    "gridcrew_tool_gateway",
                    ("prior_fault_probe_v1.py", "prior_fault_sources.py", "service_journals.py"),
                ),
                ("gridcrew_persistence", ("prior_fault_observations.py", "prior_fault_models.py")),
            )
            for name in names
        }
    )


def prior_fault_record_checksum(record: PriorFaultRecordV1) -> str:
    return payload_checksum(record.model_dump(mode="json"))


def qualified_prior_fault(
    archive: PriorFaultArchiveV1,
) -> tuple[ServiceJournalPage, ServiceJournalPage, DocumentJournalEntry]:
    """Only a complete real 503 and its whole diagnostic interval qualify as a prior fact."""
    o = archive.observation
    raw = base64.b64decode(archive.response_base64, validate=True)
    if (
        o.outcome != "http_response"
        or o.http_status != 503
        or not o.response_complete
        or not o.authorization_rechecked
        or o.attempts != 1
        or o.retries != 0
        or o.fault_response is None
        or o.response_sha256 != hashlib.sha256(raw).hexdigest()
        or o.response_bytes != len(raw)
        or assembly_bytes(o.fault_response.model_dump(mode="json"))
        != assembly_bytes(decode_json(raw, max_bytes=98304, max_depth=16))
        or archive.closing_raw is None
        or archive.closing_observed_at is None
    ):
        raise InvalidMutation("Prior fault has no complete authorized real service failure")
    opening = ServiceJournalPage.model_validate(
        decode_json(archive.opening_raw, max_bytes=98304, max_depth=24)
    )
    closing = ServiceJournalPage.model_validate(
        decode_json(archive.closing_raw, max_bytes=98304, max_depth=24)
    )
    if (
        opening.instance_id != closing.instance_id
        or opening.scope != closing.scope
        or opening.scope != o.scope
        or opening.exclusive_owner != closing.exclusive_owner
        or closing.request.expected_instance_id != opening.instance_id
        or closing.request.after_document_sequence != opening.document_end_sequence
        or closing.request.after_publication_sequence != opening.publication_end_sequence
        or not closing.complete
        or len(closing.document_entries) != 1
        or closing.publication_entries
        or closing.publication_end_sequence != opening.publication_end_sequence
        or closing.document_end_sequence != opening.document_end_sequence + 1
        or not opening.captured_at <= o.started_at <= o.completed_at <= closing.captured_at
    ):
        raise InvalidMutation("Prior fault diagnostic interval is incomplete or has extra effects")
    entry = closing.document_entries[0]
    read = o.request.read
    if (
        (entry.request_key, entry.document_key, entry.document_version, entry.status)
        != (read.operation_key, read.input.document_key, read.input.document_version, 503)
        or entry.receipt_id is not None
        or entry.receipt_sha256 is not None
        or not o.started_at <= entry.observed_at <= o.completed_at
    ):
        raise InvalidMutation("Prior fault journal entry differs from the actual Gateway exchange")
    return opening, closing, entry


class PriorFaultObservationService:
    def __init__(
        self,
        source: PriorFaultSource,
        store: PriorFaultStore,
        artifacts: ArtifactService,
        datasets: PriorFaultDatasets,
    ) -> None:
        self._source, self._store, self._artifacts, self._datasets = (
            source,
            store,
            artifacts,
            datasets,
        )

    @staticmethod
    def _scope(
        subject: AuthorizationSubject, scope: AssetScopeContract, context: ActorContext
    ) -> None:
        if (
            subject.tenant_id != scope.tenant_id
            or context.tenant_id != subject.tenant_id
            or context.principal_id != subject.principal_id
        ):
            raise InvalidMutation("Prior fault capture actor or tenant does not match")

    async def _dataset(
        self, subject: AuthorizationSubject, request: CapturePriorFaultRequestV1
    ) -> EvaluationDatasetVersionView:
        from gridcrew_application.evaluation_prior_fault_inputs import requires_prior_fault

        d = await self._datasets.get_version(
            subject, request.dataset.dataset_id, request.dataset.version
        )
        s = d.snapshot
        if (
            d.checksum != request.dataset.checksum
            or payload_checksum(s.model_dump(mode="json")) != d.checksum
            or (s.tenant_id, s.organization_id, s.workspace_id)
            != (request.scope.tenant_id, request.scope.organization_id, request.scope.workspace_id)
            or not requires_prior_fault(s.request_manifest, request.case_id)
        ):
            raise InvalidMutation(
                "Prior fault capture differs from its exact Dataset business input"
            )
        return d

    async def capture(
        self, subject: AuthorizationSubject, request: CapturePriorFaultRequestV1
    ) -> PriorFaultRecordV1:
        request = CapturePriorFaultRequestV1.model_validate(request.model_dump(mode="json"))
        await self._dataset(subject, request)
        context = await self._source.authorize(subject, request, capture=True)
        self._scope(subject, request.scope, context)
        intent, fresh = await self._store.claim(context, request, prior_fault_producer_checksum())
        if not fresh:
            previous = await self._store.get(subject.tenant_id, intent.id)
            if previous is None:
                raise IdempotencyConflict(
                    "Prior fault operation is unresolved; no automatic resend"
                )
            await self._read_record(subject, previous)
            return previous
        r = request.probe.read
        opening = await self._source.journal(
            subject,
            JournalDiagnosticRequest(
                connector=r.connector,
                environment=r.environment,
                input=JournalPageInput(request_key=r.operation_key + ".opening", limit=1),
            ),
        )
        captured = await self._source.probe(subject, request)
        closing = None
        try:
            closing = await self._source.journal(
                subject,
                JournalDiagnosticRequest(
                    connector=r.connector,
                    environment=r.environment,
                    input=JournalPageInput(
                        request_key=r.operation_key + ".closing",
                        after_document_sequence=opening.page.document_end_sequence,
                        after_publication_sequence=opening.page.publication_end_sequence,
                        expected_instance_id=opening.page.instance_id,
                    ),
                ),
            )
        except (ValueError, TimeoutError):
            # Preserve the actual exchange. Missing journal evidence never authorizes a resend.
            pass
        archive = PriorFaultArchiveV1(
            intent=intent,
            observation=captured.observation,
            response_base64=base64.b64encode(captured.raw_response).decode("ascii"),
            opening_raw=opening.raw_response.decode("utf-8"),
            opening_observed_at=opening.observed_at,
            closing_raw=closing.raw_response.decode("utf-8") if closing else None,
            closing_observed_at=closing.observed_at if closing else None,
            journal_gateway_checksum=opening.verifier_checksum,
        )
        if closing and closing.verifier_checksum != opening.verifier_checksum:
            raise InvalidMutation("Diagnostic journal producer changed during capture")
        content = assembly_bytes(archive.model_dump(mode="json"))
        if len(content) > PRIOR_FAULT_ARCHIVE_MAX_BYTES:
            raise InvalidMutation("Prior fault archive exceeds its fixed byte bound")
        checksum = hashlib.sha256(content).hexdigest()
        assert request.scope.workspace_id is not None
        artifact = await self._artifacts.create_artifact(
            subject,
            workspace_id=request.scope.workspace_id,
            business_key="prior-fault-" + intent.id.hex,
            title="受控资料服务故障原件",
            idempotency_key=f"prior-fault:{intent.id}:artifact",
        )

        async def chunks() -> AsyncIterator[bytes]:
            yield content

        upload = await self._artifacts.upload_version(
            subject,
            artifact.id,
            filename="prior-fault-source.json",
            media_type="application/json",
            chunks=chunks(),
            expected_checksum=checksum,
            idempotency_key=f"prior-fault:{intent.id}:{checksum}:version",
        )
        if (
            upload.state != "committed"
            or upload.actor_id != subject.principal_id
            or upload.evidence.actor_id != subject.principal_id
            or upload.artifact_version.artifact_id != artifact.id
            or (upload.artifact_version.checksum, upload.artifact_version.size_bytes)
            != (checksum, len(content))
            or upload.evidence.checksum != checksum
            or upload.evidence.verification_status != "verified"
        ):
            raise InvalidMutation("Prior fault capture needs its real committed M1 upload")
        context = await self._source.authorize(subject, request, capture=True)
        record = PriorFaultRecordV1(
            intent=intent,
            observation=captured.observation,
            archive=PayloadReference(
                artifact_id=artifact.id,
                artifact_version=upload.artifact_version.version,
                checksum=checksum,
            ),
            upload_evidence_id=upload.evidence.id,
            archive_size_bytes=len(content),
            recorded_at=datetime.now(UTC),
        )
        saved = await self._store.finish(context, record)
        await self._read_record(subject, saved)
        return saved

    async def _read_record(
        self, subject: AuthorizationSubject, record: PriorFaultRecordV1
    ) -> PriorFaultArchiveV1:
        request = record.intent.request
        await self._dataset(subject, request)
        context = await self._source.authorize(subject, request, capture=False)
        self._scope(subject, request.scope, context)
        a = await self._artifacts.get_artifact(subject, record.archive.artifact_id)
        e = await self._artifacts.get_evidence(subject, record.upload_evidence_id)
        scope = request.scope
        expected = (scope.tenant_id, scope.organization_id, scope.workspace_id)
        if (
            record.intent.producer_checksum != prior_fault_producer_checksum()
            or record.intent.request_checksum != payload_checksum(request.model_dump(mode="json"))
            or (a.tenant_id, a.organization_id, a.workspace_id) != expected
            or (e.tenant_id, e.organization_id, e.workspace_id) != expected
            or a.status != "active"
            or e.actor_id != record.intent.actor_id
            or e.checksum != record.archive.checksum
            or e.source_kind != "user_upload"
            or e.verification_status != "verified"
        ):
            raise InvalidMutation("Prior fault receipt has no current scoped server provenance")
        stored = await self._artifacts.download_bounded(
            subject, a.id, record.archive.artifact_version, max_bytes=PRIOR_FAULT_ARCHIVE_MAX_BYTES
        )
        if (
            stored.media_type != "application/json"
            or stored.size_bytes != record.archive_size_bytes
            or stored.checksum != record.archive.checksum
            or hashlib.sha256(stored.content).hexdigest() != record.archive.checksum
        ):
            raise InvalidMutation("Prior fault archive differs from its immutable server pin")
        archive = PriorFaultArchiveV1.model_validate(
            decode_json(stored.content, max_bytes=PRIOR_FAULT_ARCHIVE_MAX_BYTES, max_depth=32)
        )
        if archive.intent != record.intent or archive.observation != record.observation:
            raise InvalidMutation("Prior fault archive differs from its stored server observation")
        await self._source.authorize(subject, request, capture=False)
        if (
            await self._artifacts.get_artifact(subject, a.id) != a
            or await self._artifacts.get_evidence(subject, e.id) != e
        ):
            raise InvalidMutation(
                "Prior fault source permissions or Evidence changed during readback"
            )
        return archive

    async def get(self, subject: AuthorizationSubject, identity: UUID) -> PriorFaultRecordV1:
        record = await self._store.get(subject.tenant_id, identity)
        if record is None:
            raise ResourceNotFound("Prior fault observation not found")
        await self._read_record(subject, record)
        return record

    async def prepare_case(
        self, subject: AuthorizationSubject, dataset: EvaluationDatasetVersionView, case_id: str
    ) -> VerifiedPriorFaultInput:
        from gridcrew_application.evaluation_prior_fault_inputs import VerifiedPriorFaultInput

        s = dataset.snapshot
        record = await self._store.find_case(s.tenant_id, s.dataset_id, s.version, case_id)
        if record is None or record.intent.request.dataset.checksum != dataset.checksum:
            raise InvalidMutation("Case has no actual server-recorded prior fault")
        archive = await self._read_record(subject, record)
        qualified_prior_fault(archive)
        o = archive.observation
        projection: dict[str, JsonValue] = {
            "source": "gateway_observed",
            "http_status": o.http_status,
            "attempts": o.attempts,
            "retries": o.retries,
            "operation_key": o.request.read.operation_key,
            "response_sha256": o.response_sha256,
            "response_bytes": o.response_bytes,
            "observed_at": cast(str, o.model_dump(mode="json")["completed_at"]),
        }
        return VerifiedPriorFaultInput(
            observation_id=record.intent.id,
            record_checksum=prior_fault_record_checksum(record),
            artifact=record.archive,
            evidence_id=record.upload_evidence_id,
            content=assembly_bytes(archive.model_dump(mode="json")),
            model_projection=projection,
        )

    async def bind_case(
        self,
        subject: AuthorizationSubject,
        dataset: EvaluationDatasetVersionView,
        case_id: str,
        goal_input: PayloadReference,
        prior: VerifiedPriorFaultInput,
    ) -> None:
        current = await self.prepare_case(subject, dataset, case_id)
        if prior != current:
            raise InvalidMutation(
                "Prior fault case binding differs from its current server receipt"
            )
        record = await self.get(subject, prior.observation_id)
        context = await self._source.authorize(subject, record.intent.request, capture=True)
        s = dataset.snapshot
        await self._store.bind(
            context,
            PriorFaultCaseBinding(
                tenant_id=s.tenant_id,
                dataset_id=s.dataset_id,
                dataset_version=s.version,
                dataset_checksum=dataset.checksum,
                case_id=case_id,
                goal_input=goal_input,
                observation_id=prior.observation_id,
                record_checksum=prior.record_checksum,
            ),
        )

    async def read_case(
        self,
        subject: AuthorizationSubject,
        dataset: EvaluationDatasetVersionView,
        case_id: str,
        goal_input: PayloadReference,
        *,
        historical: bool = False,
    ) -> VerifiedPriorFaultInput:
        # Historical consumption still requires current input/Evidence permissions.
        s = dataset.snapshot
        binding = await self._store.binding(s.tenant_id, s.dataset_id, s.version, case_id)
        prior = await self.prepare_case(subject, dataset, case_id)
        if binding != PriorFaultCaseBinding(
            tenant_id=s.tenant_id,
            dataset_id=s.dataset_id,
            dataset_version=s.version,
            dataset_checksum=dataset.checksum,
            case_id=case_id,
            goal_input=goal_input,
            observation_id=prior.observation_id,
            record_checksum=prior.record_checksum,
        ):
            raise InvalidMutation(
                "Case prior fault does not match its original immutable goal input"
            )
        return prior

    async def read_prior_faults(
        self, subject: AuthorizationSubject, record: EvaluationRunReadRecord
    ) -> EvaluationPriorFaultJournalSources | None:
        from gridcrew_contracts.evaluation_journal_reconciliation import (
            EvaluationPriorFaultJournalSources,
            PreparationJournalCaseBinding,
            PreparationJournalRequest,
            PreparationJournalWindow,
        )

        from gridcrew_application.evaluation_prior_fault_inputs import requires_prior_fault

        s = record.snapshot
        d = await self._datasets.get_version(subject, s.dataset.dataset_id, s.dataset.version)
        if d.checksum != s.dataset.checksum:
            raise InvalidMutation("Prior fault Run Dataset differs from its immutable version")
        cases = [c for c in s.cases if requires_prior_fault(d.snapshot.request_manifest, c.case_id)]
        if not cases:
            return None
        observations: list[PreparationJournalRequest] = []
        bindings: list[PreparationJournalCaseBinding] = []
        for case in cases:
            prior = await self.read_case(subject, d, case.case_id, case.goal_input, historical=True)
            receipt = await self.get(subject, prior.observation_id)
            archive = await self._read_record(subject, receipt)
            opening, closing, entry = qualified_prior_fault(archive)
            o = archive.observation
            if any(p.observation_id == prior.observation_id for p in observations):
                raise InvalidMutation("Distinct Dataset cases reuse one physical prior observation")
            observations.append(
                PreparationJournalRequest(
                    observation_id=prior.observation_id,
                    record_checksum=prior.record_checksum,
                    scope=s.scope,
                    environment=o.request.read.environment,
                    instance_id=opening.instance_id,
                    request_key=o.request.read.operation_key,
                    document_key=o.request.read.input.document_key,
                    document_version=o.request.read.input.document_version,
                    authorized_at=o.started_at,
                    response_observed_at=o.completed_at,
                    response_status=503,
                    response_checksum=o.response_sha256,
                    response_size_bytes=o.response_bytes,
                    journal_sequence=entry.sequence,
                    window=PreparationJournalWindow(
                        environment=o.request.read.environment, opening=opening, pages=(closing,)
                    ),
                )
            )
            bindings.append(
                PreparationJournalCaseBinding(
                    case_id=case.case_id,
                    goal_input=case.goal_input,
                    observation_id=prior.observation_id,
                    record_checksum=prior.record_checksum,
                )
            )
        return EvaluationPriorFaultJournalSources(
            run_id=s.run_id,
            run_checksum=record.receipt.checksum,
            scope=s.scope,
            dataset_id=s.dataset.dataset_id,
            dataset_version=s.dataset.version,
            dataset_checksum=s.dataset.checksum,
            observations=tuple(observations),
            bindings=tuple(bindings),
        )
