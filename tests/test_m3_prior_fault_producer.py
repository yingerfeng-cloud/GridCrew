"""Producer unit ports, no HTTP/PG/model/E2E claim or real Artifact upload."""

import asyncio
import base64
import hashlib
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from importlib import import_module
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import Request
from gridcrew_api.app import _platform_subject, create_app
from gridcrew_api.runtime import ApiRuntime
from gridcrew_application import (
    ActorContext,
    ArtifactService,
    AuthorizationDenied,
    AuthorizationSubject,
    IdempotencyConflict,
    InvalidMutation,
    ResourceNotFound,
)
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_prior_fault_inputs import VerifiedPriorFaultInput
from gridcrew_application.evaluation_request_inputs import synthetic_request_manifest
from gridcrew_application.prior_fault_observations import (
    PriorFaultCapture,
    PriorFaultCaseBinding,
    PriorFaultDatasets,
    PriorFaultJournalCapture,
    PriorFaultObservationService,
    PriorFaultSource,
    PriorFaultStore,
    qualified_prior_fault,
)
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, PayloadReference
from gridcrew_contracts.document_connector import ConnectorDiagnosticReadRequest, DocumentReadInput
from gridcrew_contracts.employee_assembly import assembly_bytes
from gridcrew_contracts.evaluation_datasets import EvaluationDatasetVersionView
from gridcrew_contracts.evaluation_suites import DatasetVersionReference
from gridcrew_contracts.prior_fault_observations import (
    PriorFaultDocumentFailureV1,
    PriorFaultObservationV1,
    PriorFaultProbeRequestV1,
    prior_fault_observation_identity,
)
from gridcrew_contracts.prior_fault_records import (
    CapturePriorFaultRequestV1,
    PriorFaultArchiveV1,
    PriorFaultIntentV1,
    PriorFaultRecordV1,
)
from gridcrew_contracts.service_journals import (
    DocumentJournalEntry,
    JournalDiagnosticRequest,
    ServiceJournalPage,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability import create_noop_observability
from gridcrew_persistence.models import Artifact

from scripts.generate_openapi import generated_settings
from tests.fixtures.m3_evaluation_runs import EvaluationRunFixture


class StorePort:
    def __init__(self) -> None:
        self.lock = asyncio.Lock()
        self.intent: PriorFaultIntentV1 | None = None
        self.records: dict[UUID, PriorFaultRecordV1] = {}
        self.bound: PriorFaultCaseBinding | None = None
        self.claims = self.finishes = 0

    async def claim(
        self, context: ActorContext, request: CapturePriorFaultRequestV1, producer: str
    ) -> tuple[PriorFaultIntentV1, bool]:
        async with self.lock:
            self.claims += 1
            if self.intent is not None:
                assert self.intent.request == request
                return self.intent, False
            self.intent = PriorFaultIntentV1(
                id=prior_fault_observation_identity(
                    context.tenant_id, request.probe.read.operation_key
                ),
                tenant_id=context.tenant_id,
                actor_id=context.principal_id,
                request=request,
                request_checksum=payload_checksum(request.model_dump(mode="json")),
                producer_checksum=producer,
                created_at=datetime.now(UTC) - timedelta(seconds=20),
            )
            return self.intent, True

    async def finish(self, _: ActorContext, record: PriorFaultRecordV1) -> PriorFaultRecordV1:
        self.finishes += 1
        assert record.intent.id not in self.records
        self.records[record.intent.id] = record
        return record

    async def get(self, tenant: UUID, identity: UUID) -> PriorFaultRecordV1 | None:
        result = self.records.get(identity)
        return result if result and result.intent.tenant_id == tenant else None

    async def find_case(
        self, tenant: UUID, dataset: UUID, version: int, case_id: str
    ) -> PriorFaultRecordV1 | None:
        return next(
            (
                r
                for r in self.records.values()
                if (
                    r.intent.tenant_id,
                    r.intent.request.dataset.dataset_id,
                    r.intent.request.dataset.version,
                    r.intent.request.case_id,
                )
                == (tenant, dataset, version, case_id)
            ),
            None,
        )

    async def bind(self, _: ActorContext, binding: PriorFaultCaseBinding) -> None:
        if self.bound is not None and self.bound != binding:
            raise InvalidMutation("Unit immutable binding port refuses replacement")
        self.bound = binding

    async def binding(
        self, tenant: UUID, dataset: UUID, version: int, case_id: str
    ) -> PriorFaultCaseBinding | None:
        b = self.bound
        return (
            b
            if b
            and (b.tenant_id, b.dataset_id, b.dataset_version, b.case_id)
            == (tenant, dataset, version, case_id)
            else None
        )


class ArtifactsPort:
    def __init__(self, scope: AssetScopeContract) -> None:
        self.scope = scope
        self.a: Any = None
        self.e: Any = None
        self.data = b""
        self.uploads = 0
        self.downloads = 0

    async def create_artifact(self, _: AuthorizationSubject, **__: Any) -> Any:
        self.a = SimpleNamespace(id=uuid4(), status="active", **self.scope.model_dump())
        return self.a

    async def upload_version(
        self, subject: AuthorizationSubject, identity: UUID, **values: Any
    ) -> Any:
        self.data = b"".join([chunk async for chunk in values["chunks"]])
        sha = hashlib.sha256(self.data).hexdigest()
        assert sha == values["expected_checksum"] and identity == self.a.id
        self.uploads += 1
        self.e = SimpleNamespace(
            id=uuid4(),
            actor_id=subject.principal_id,
            checksum=sha,
            source_kind="user_upload",
            verification_status="verified",
            **self.scope.model_dump(),
        )
        version = SimpleNamespace(
            artifact_id=identity, version=1, checksum=sha, size_bytes=len(self.data)
        )
        return SimpleNamespace(
            state="committed",
            actor_id=subject.principal_id,
            evidence=self.e,
            artifact_version=version,
        )

    async def get_artifact(self, _: AuthorizationSubject, identity: UUID) -> Any:
        if self.a is None or self.a.id != identity:
            raise ResourceNotFound("Unit Artifact port has no requested identity")
        return self.a

    async def get_evidence(self, _: AuthorizationSubject, identity: UUID) -> Any:
        if self.e is None or self.e.id != identity:
            raise ResourceNotFound("Unit Evidence port has no requested identity")
        return self.e

    async def download_bounded(
        self, _: AuthorizationSubject, identity: UUID, version: int, *, max_bytes: int
    ) -> ArtifactDownload:
        self.downloads += 1
        assert identity == self.a.id and version == 1 and len(self.data) <= max_bytes
        return ArtifactDownload(
            "unit-archive", "application/json", self.e.checksum, len(self.data), self.data
        )


class SourcePort:
    def __init__(self, subject: AuthorizationSubject, scope: AssetScopeContract) -> None:
        self.context = ActorContext(
            subject.principal_id,
            subject.actor_type,
            subject.authentication_method,
            subject.tenant_id,
            uuid4(),
            correlation_id="unit-prior-producer",
            trace_id="1" * 32,
        )
        self.scope = scope
        self.stamp = datetime.now(UTC) - timedelta(seconds=10)
        self.instance = uuid4()
        self.calls = self.journals = 0
        self.unknown = self.missing_closing = False
        self.denied = False
        self.gate: asyncio.Event | None = None
        self.entered = asyncio.Event()
        self.pages: list[ServiceJournalPage] = []

    async def authorize(
        self, _: AuthorizationSubject, __: CapturePriorFaultRequestV1, *, capture: bool
    ) -> ActorContext:
        if self.denied:
            raise AuthorizationDenied("Unit current diagnostic/source permission revoked")
        return self.context

    async def probe(
        self, _: AuthorizationSubject, request: CapturePriorFaultRequestV1
    ) -> PriorFaultCapture:
        self.calls += 1
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        read = request.probe.read
        fault = PriorFaultDocumentFailureV1(
            profile="gridcrew.synthetic-document-fault.v1",
            status=503,
            error="synthetic_document_unavailable",
            request_key=read.operation_key,
            service_version="gridcrew.synthetic-document-service.v1",
            document_key=read.input.document_key,
            document_version=read.input.document_version,
            checksum=read.input.expected_checksum,
            data_time=self.stamp,
        )
        raw = b"" if self.unknown else assembly_bytes(fault.model_dump(mode="json"))
        o = PriorFaultObservationV1(
            id=prior_fault_observation_identity(self.scope.tenant_id, read.operation_key),
            tenant_id=self.scope.tenant_id,
            actor_principal_id=self.context.principal_id,
            scope=self.scope,
            operation_key=read.operation_key,
            request=request.probe,
            request_checksum=payload_checksum(request.probe.model_dump(mode="json")),
            tool_implementation_digest="1" * 64,
            connector_implementation_digest="2" * 64,
            target_checksum="3" * 64,
            started_at=self.stamp,
            completed_at=self.stamp + timedelta(seconds=1),
            outcome="unknown" if self.unknown else "http_response",
            http_status=None if self.unknown else 503,
            response_sha256=hashlib.sha256(raw).hexdigest(),
            response_bytes=len(raw),
            response_media_type=None if self.unknown else "application/json",
            response_complete=not self.unknown,
            authorization_rechecked=True,
            unknown_reason="timeout" if self.unknown else None,
            fault_response=None if self.unknown else fault,
        )
        return PriorFaultCapture(o, raw)

    async def journal(
        self, _: AuthorizationSubject, request: JournalDiagnosticRequest
    ) -> PriorFaultJournalCapture:
        self.journals += 1
        close = self.journals % 2 == 0
        if close and self.missing_closing:
            raise TimeoutError("Unit missing closing journal")
        read = request.input.request_key.removesuffix(".closing")
        entries = (
            (
                DocumentJournalEntry(
                    sequence=1,
                    request_key=read,
                    document_key="source.unavailable",
                    document_version=1,
                    status=503,
                    receipt_id=None,
                    receipt_sha256=None,
                    observed_at=self.stamp + timedelta(milliseconds=500),
                ),
            )
            if close
            else ()
        )
        page = ServiceJournalPage(
            instance_id=self.instance,
            scope=self.scope,
            request=request.input,
            service_version="gridcrew.synthetic-document-service.v1",
            document_end_sequence=int(close),
            publication_end_sequence=0,
            next_document_sequence=int(close),
            next_publication_sequence=0,
            document_entries=entries,
            publication_entries=(),
            complete=True,
            captured_at=self.stamp + timedelta(seconds=2 if close else -1),
        )
        self.pages.append(page)
        return PriorFaultJournalCapture(
            page, page.model_dump_json().encode(), page.captured_at, "4" * 64
        )


class DatasetsPort:
    def __init__(self, record: EvaluationDatasetVersionView) -> None:
        self.record = record

    async def get_version(
        self, _: AuthorizationSubject, identity: UUID, version: int
    ) -> EvaluationDatasetVersionView:
        assert (identity, version) == (
            self.record.snapshot.dataset_id,
            self.record.snapshot.version,
        )
        return self.record


def producer(monkeypatch: pytest.MonkeyPatch) -> Any:
    f = EvaluationRunFixture()
    snapshot = f.dataset.snapshot.model_copy(
        update={"schema_version": 2, "request_manifest": synthetic_request_manifest(version=3)}
    )
    dataset = f.dataset.model_copy(
        update={
            "snapshot": snapshot,
            "checksum": payload_checksum(snapshot.model_dump(mode="json")),
        }
    )
    s = snapshot
    scope = AssetScopeContract(
        tenant_id=s.tenant_id, organization_id=s.organization_id, workspace_id=s.workspace_id
    )
    source, store, artifacts = SourcePort(f.subject, scope), StorePort(), ArtifactsPort(scope)

    def ref(kind: Any) -> AssetVersionContract:
        return AssetVersionContract(
            kind=kind, scope=scope, object_id=uuid4(), version=1, checksum="a" * 64
        )

    request = CapturePriorFaultRequestV1(
        scope=scope,
        dataset=DatasetVersionReference(
            dataset_id=s.dataset_id, version=s.version, checksum=dataset.checksum
        ),
        case_id="source_cite-S05",
        probe=PriorFaultProbeRequestV1(
            tool=ref("tool"),
            read=ConnectorDiagnosticReadRequest(
                operation_key="unit.actual.single",
                connector=ref("connector"),
                environment=ref("connector_environment"),
                input=DocumentReadInput(
                    document_key="source.unavailable",
                    document_version=1,
                    expected_checksum="b" * 64,
                ),
            ),
        ),
    )
    monkeypatch.setattr(
        "gridcrew_application.prior_fault_observations.prior_fault_producer_checksum",
        lambda: "9" * 64,
    )
    service = PriorFaultObservationService(
        cast(PriorFaultSource, source),
        cast(PriorFaultStore, store),
        cast(ArtifactService, artifacts),
        cast(PriorFaultDatasets, DatasetsPort(dataset)),
    )
    return SimpleNamespace(
        service=service,
        request=request,
        subject=f.subject,
        source=source,
        store=store,
        artifacts=artifacts,
        dataset=dataset,
    )


async def test_single_claim_concurrent_duplicate_and_repeated_success_never_resend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = producer(monkeypatch)
    f.source.gate = asyncio.Event()
    first = asyncio.create_task(f.service.capture(f.subject, f.request))
    await asyncio.wait_for(f.source.entered.wait(), 1)
    with pytest.raises(IdempotencyConflict, match="unresolved"):
        await f.service.capture(f.subject, f.request)
    assert f.source.calls == 1
    f.source.gate.set()
    saved = await first
    assert await f.service.capture(f.subject, f.request) == saved
    assert f.source.calls == f.store.finishes == f.artifacts.uploads == 1


@pytest.mark.parametrize("mode", ["unknown", "missing_closing"])
async def test_unknown_or_missing_journal_is_preserved_but_cannot_be_qualified_or_resent(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    f = producer(monkeypatch)
    setattr(f.source, mode, True)
    saved = await f.service.capture(f.subject, f.request)
    assert await f.service.capture(f.subject, f.request) == saved
    with pytest.raises(InvalidMutation):
        await f.service.prepare_case(f.subject, f.dataset, f.request.case_id)
    assert f.source.calls == 1


@pytest.mark.parametrize(
    "damage", ["raw_sha", "extra_entry", "scope", "operation", "sequence", "status"]
)
async def test_qualified_fact_requires_actual_raw_bytes_and_exact_whole_journal(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    f = producer(monkeypatch)
    await f.service.capture(f.subject, f.request)
    archive = PriorFaultArchiveV1.model_validate_json(f.artifacts.data)
    assert qualified_prior_fault(archive)[2].status == 503
    if damage == "raw_sha":
        archive = archive.model_copy(update={"response_base64": base64.b64encode(b"{}").decode()})
    else:
        assert archive.closing_raw is not None
        closing = ServiceJournalPage.model_validate_json(archive.closing_raw)
        entry = closing.document_entries[0]
        if damage == "extra_entry":
            closing = closing.model_copy(
                update={
                    "document_entries": (entry, entry.model_copy(update={"sequence": 2})),
                    "document_end_sequence": 2,
                    "next_document_sequence": 2,
                }
            )
        elif damage == "scope":
            closing = closing.model_copy(
                update={"scope": closing.scope.model_copy(update={"workspace_id": uuid4()})}
            )
        elif damage == "sequence":
            closing = closing.model_copy(
                update={
                    "request": closing.request.model_copy(update={"after_document_sequence": 1}),
                    "document_entries": (entry.model_copy(update={"sequence": 2}),),
                    "document_end_sequence": 2,
                    "next_document_sequence": 2,
                }
            )
        else:
            entry = (
                entry.model_copy(update={"request_key": "wrong.operation"})
                if damage == "operation"
                else entry.model_copy(update={"status": 404})
            )
            closing = closing.model_copy(update={"document_entries": (entry,)})
        archive = archive.model_copy(update={"closing_raw": closing.model_dump_json()})
    with pytest.raises((InvalidMutation, ValueError)):
        qualified_prior_fault(archive)


@pytest.mark.parametrize(
    "damage",
    [
        "bytes",
        "evidence_kind",
        "evidence_actor",
        "artifact_scope",
        "record_archive",
        "record_observation",
        "producer_pin",
    ],
)
async def test_upload_labels_or_forged_artifact_evidence_cannot_replace_server_record(
    monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    f = producer(monkeypatch)
    saved = await f.service.capture(f.subject, f.request)
    if damage == "bytes":
        f.artifacts.data = b"{}"
    elif damage == "evidence_kind":
        f.artifacts.e.source_kind = "caller_claimed_prior_fault"
    elif damage == "evidence_actor":
        f.artifacts.e.actor_id = uuid4()
    elif damage == "artifact_scope":
        f.artifacts.a.workspace_id = uuid4()
    elif damage == "record_archive":
        f.store.records[saved.intent.id] = saved.model_copy(
            update={"archive": saved.archive.model_copy(update={"checksum": "0" * 64})}
        )
    elif damage == "record_observation":
        f.store.records[saved.intent.id] = saved.model_copy(
            update={
                "observation": saved.observation.model_copy(update={"response_sha256": "0" * 64})
            }
        )
    else:
        f.store.records[saved.intent.id] = saved.model_copy(
            update={"intent": saved.intent.model_copy(update={"producer_checksum": "0" * 64})}
        )
    with pytest.raises((InvalidMutation, ValueError)):
        await f.service.get(f.subject, saved.intent.id)
    assert f.source.calls == 1


@pytest.mark.parametrize("field", ["tenant_id", "principal_id"])
async def test_wrong_current_context_stops_before_claim_or_any_get(
    monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    f = producer(monkeypatch)
    f.source.context = replace(f.source.context, **{field: uuid4()})
    with pytest.raises(InvalidMutation):
        await f.service.capture(f.subject, f.request)
    assert f.store.claims == f.source.calls == f.source.journals == f.artifacts.uploads == 0


async def test_cancelled_inflight_intent_is_not_automatically_resent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = producer(monkeypatch)
    f.source.gate = asyncio.Event()
    pending = asyncio.create_task(f.service.capture(f.subject, f.request))
    await asyncio.wait_for(f.source.entered.wait(), 1)
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    with pytest.raises(IdempotencyConflict, match="unresolved"):
        await f.service.capture(f.subject, f.request)
    assert f.source.calls == 1 and not f.store.records and not f.artifacts.uploads


async def test_case_binding_rejects_changed_prior_goal_case_and_dataset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = producer(monkeypatch)
    await f.service.capture(f.subject, f.request)
    prior = await f.service.prepare_case(f.subject, f.dataset, f.request.case_id)
    assert isinstance(prior, VerifiedPriorFaultInput)
    goal = PayloadReference(artifact_id=uuid4(), artifact_version=1, checksum="c" * 64)
    await f.service.bind_case(f.subject, f.dataset, f.request.case_id, goal, prior)
    assert await f.service.read_case(f.subject, f.dataset, f.request.case_id, goal) == prior
    with pytest.raises(InvalidMutation):
        await f.service.bind_case(
            f.subject, f.dataset, f.request.case_id, goal, replace(prior, evidence_id=uuid4())
        )
    with pytest.raises(InvalidMutation):
        await f.service.read_case(
            f.subject, f.dataset, f.request.case_id, goal.model_copy(update={"checksum": "d" * 64})
        )
    with pytest.raises(InvalidMutation):
        await f.service.read_case(f.subject, f.dataset, "file_verify-S05", goal)
    bad_dataset = f.dataset.model_copy(update={"checksum": "e" * 64})
    with pytest.raises(InvalidMutation):
        await f.service.read_case(f.subject, bad_dataset, f.request.case_id, goal)
    assert f.source.calls == 1


def route_port(f: Any) -> Any:
    """Use real app routes/validation/error mapping with explicit producer/IAM/storage ports."""
    runtime = SimpleNamespace(
        prior_fault_observations=f.service,
        observability=create_noop_observability(),
        authentication=None,
    )
    app = create_app(generated_settings(), runtime_override=cast(ApiRuntime, runtime))
    app.state.runtime = runtime

    async def current_subject(_: Request) -> AuthorizationSubject:
        return cast(AuthorizationSubject, f.subject)

    app.dependency_overrides[_platform_subject] = current_subject
    return app


async def test_real_capture_and_get_routes_enforce_current_permission_before_physical_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = producer(monkeypatch)
    saved = await f.service.capture(f.subject, f.request)
    before = (
        f.source.calls,
        f.source.journals,
        f.artifacts.uploads,
        f.artifacts.downloads,
        f.store.claims,
    )
    f.source.denied = True
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=route_port(f)), base_url="http://unit-asgi"
    ) as client:
        capture = await client.post(
            "/api/v1/connector-prior-fault-observations", json=f.request.model_dump(mode="json")
        )
        get = await client.get(f"/api/v1/connector-prior-fault-observations/{saved.intent.id}")
    assert capture.status_code == get.status_code == 403
    assert "archive" not in get.json() and "observation" not in get.json()
    assert before == (
        f.source.calls,
        f.source.journals,
        f.artifacts.uploads,
        f.artifacts.downloads,
        f.store.claims,
    )


async def test_real_capture_route_cannot_accept_caller_response_archive_or_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = producer(monkeypatch)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=route_port(f)), base_url="http://unit-asgi"
    ) as client:
        for field, value in (
            ("response_base64", "e30="),
            ("observation", {"http_status": 503}),
            ("archive", {"checksum": "a" * 64}),
            ("upload_evidence_id", str(uuid4())),
        ):
            payload = {**f.request.model_dump(mode="json"), field: value}
            response = await client.post("/api/v1/connector-prior-fault-observations", json=payload)
            assert response.status_code == 422, response.text
    assert f.store.claims == f.source.calls == f.source.journals == f.artifacts.uploads == 0


def test_0090_artifact_scope_checks_use_existing_workspace_org_columns() -> None:
    """Static native-column regression; actual trigger execution still needs the PG gate."""
    assert "organization_id" not in Artifact.__table__.columns
    ddl = import_module("migrations.versions.0090_m3_prior_fault_records").DDL
    assert "a.organization_id" not in ddl, (
        "artifacts has no organization_id; join its tenant/workspace to workspaces "
        "for the receipt and goal-input organization checks"
    )
