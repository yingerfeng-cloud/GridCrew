"""Real M1 service with explicit memory persistence/blob/IAM boundaries for journal tests."""

import hashlib
from dataclasses import replace
from datetime import UTC, datetime
from typing import cast
from uuid import UUID, uuid4, uuid5

from gridcrew_application import (
    ActorContext,
    ArtifactRecord,
    ArtifactService,
    AuthorizationDenied,
    AuthorizationService,
    AuthorizationSubject,
    MutationMetadata,
)
from gridcrew_application.artifacts import (
    ArtifactObjectStore,
    ArtifactStore,
    ArtifactUploadRecord,
    ArtifactVersionRecord,
    EvidenceRecord,
    ValidatedArtifactUpload,
)
from gridcrew_application.evaluation_journals import opening_snapshot_checksum
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract
from gridcrew_contracts.employee_assembly import (
    AssembledReleaseSnapshot,
    ReleaseDependencyManifest,
    assembly_bytes,
)
from gridcrew_contracts.evaluation_journals import (
    EvaluationJournalOpeningDocument,
    EvaluationJournalOpeningObservation,
    opening_request_key,
)
from gridcrew_contracts.evaluation_runs import EvaluationRunSnapshot
from gridcrew_contracts.service_journals import JournalDiagnosticRequest, JournalPageInput
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.evaluation_suite_models import SuiteVersion
from gridcrew_testing.m3_journals import JournalStore

from tests.fixtures.m3_evaluation_run_store import EvaluationRunSqlFixture
from tests.fixtures.m3_file_results import MemoryBlobs


class FixtureOpeningReader:
    """Actual SQLite source with an explicit collector port; not the HTTP producer."""

    def __init__(self, source: JournalStore) -> None:
        self.source = source
        self.reads = 0
        self.checks = 0
        self.denied = False

    async def read_opening(
        self,
        subject: AuthorizationSubject,
        snapshot: EvaluationRunSnapshot,
        environments: tuple[AssetVersionContract, ...],
    ) -> EvaluationJournalOpeningDocument:
        self.reads += 1
        env = environments[0]
        request = JournalDiagnosticRequest(
            connector=env.model_copy(update={"kind": "connector", "object_id": uuid4()}),
            environment=env,
            input=JournalPageInput(
                request_key=opening_request_key(snapshot.run_id, env.object_id), limit=1
            ),
        )
        raw = assembly_bytes(
            self.source.snapshot(assembly_bytes(request.input.model_dump(mode="json")))
        )
        return EvaluationJournalOpeningDocument(
            run_id=snapshot.run_id,
            scope=snapshot.scope,
            snapshot_checksum=opening_snapshot_checksum(snapshot),
            captured_by=subject.principal_id,
            collector_checksum="f" * 64,
            observations=(
                EvaluationJournalOpeningObservation(
                    request=request,
                    covered_environments=environments,
                    raw_response=raw.decode(),
                    observed_at=datetime.now(UTC),
                    gateway_checksum="e" * 64,
                ),
            ),
        )

    async def require_current(
        self, subject: AuthorizationSubject, document: EvaluationJournalOpeningDocument
    ) -> None:
        self.checks += 1
        if self.denied:
            raise AuthorizationDenied("explicit collector permission revoked")


class OpeningM1Store:
    def __init__(self, scope: AssetScopeContract) -> None:
        self.scope = scope
        self.artifacts: dict[UUID, ArtifactRecord] = {}
        self.versions: dict[tuple[UUID, int], ArtifactVersionRecord] = {}
        self.uploads: dict[UUID, ArtifactUploadRecord] = {}
        self.evidence: dict[UUID, EvidenceRecord] = {}
        self.creations: dict[str, UUID] = {}

    async def workspace_organization(self, tenant: UUID, workspace: UUID) -> UUID | None:
        assert (tenant, workspace) == (self.scope.tenant_id, self.scope.workspace_id)
        return self.scope.organization_id

    async def get_artifact(self, tenant: UUID, identity: UUID) -> ArtifactRecord | None:
        assert tenant == self.scope.tenant_id
        return self.artifacts.get(identity)

    async def get_version(
        self, tenant: UUID, identity: UUID, version: int
    ) -> ArtifactVersionRecord | None:
        assert tenant == self.scope.tenant_id
        return self.versions.get((identity, version))

    async def get_evidence(self, tenant: UUID, identity: UUID) -> EvidenceRecord | None:
        assert tenant == self.scope.tenant_id
        return self.evidence.get(identity)

    async def create_artifact(
        self,
        *,
        context: ActorContext,
        workspace_id: UUID,
        business_key: str,
        title: str,
        metadata: MutationMetadata,
    ) -> ArtifactRecord:
        identity = self.creations.setdefault(metadata.idempotency_key, uuid4())
        assert self.scope.organization_id is not None
        self.artifacts.setdefault(
            identity,
            ArtifactRecord(
                identity,
                context.tenant_id,
                self.scope.organization_id,
                workspace_id,
                business_key,
                title,
                "active",
                None,
                1,
            ),
        )
        return self.artifacts[identity]

    async def prepare_upload(
        self,
        *,
        context: ActorContext,
        artifact_id: UUID,
        operation_id: UUID,
        upload: ValidatedArtifactUpload,
        staging_key: str,
        final_key_prefix: str,
        metadata: MutationMetadata,
    ) -> ArtifactUploadRecord:
        if operation_id in self.uploads:
            assert self.uploads[operation_id].request_digest == metadata.request_digest
            return self.uploads[operation_id]
        number = 1 + max((v for i, v in self.versions if i == artifact_id), default=0)
        version = ArtifactVersionRecord(
            artifact_id,
            number,
            f"{final_key_prefix}/{number}/opening.json",
            upload.checksum,
            upload.size_bytes,
            upload.media_type,
            "pending_storage",
            "not_scanned",
            context.principal_id,
        )
        evidence = EvidenceRecord(
            uuid5(operation_id, "upload"),
            context.tenant_id,
            self.scope.organization_id,
            self.scope.workspace_id,
            "user_upload",
            upload.filename,
            str(operation_id),
            "gridcrew-api:0.0.0",
            None,
            upload.checksum,
            "verified",
            {"system_verification": {"size_bytes": upload.size_bytes}},
            1,
            context.principal_id,
            context.correlation_id,
            context.trace_id,
            datetime.now(UTC),
        )
        result = ArtifactUploadRecord(
            uuid4(),
            operation_id,
            context.principal_id,
            self.artifacts[artifact_id],
            version,
            evidence,
            "prepared",
            staging_key,
            upload.filename,
            metadata.request_digest,
        )
        self.uploads[operation_id] = result
        self.evidence[evidence.id] = evidence
        return result

    async def complete_upload(
        self, *, context: ActorContext, operation_id: UUID, expected_checksum: str
    ) -> ArtifactUploadRecord:
        record = self.uploads[operation_id]
        assert record.actor_id == context.principal_id
        assert record.artifact_version.checksum == expected_checksum
        version = replace(record.artifact_version, storage_status="available")
        parent = replace(record.artifact, current_version=version.version)
        self.artifacts[parent.id] = parent
        self.versions[parent.id, version.version] = version
        result = replace(record, artifact=parent, artifact_version=version, state="committed")
        self.uploads[operation_id] = result
        return result


def opening_artifacts(
    scope: AssetScopeContract, authorization: AuthorizationService
) -> tuple[ArtifactService, OpeningM1Store, MemoryBlobs]:
    store, blobs = OpeningM1Store(scope), MemoryBlobs()
    return (
        ArtifactService(
            authorization,
            cast(ArtifactStore, store),
            cast(ArtifactObjectStore, blobs),
            environment="test",
            max_upload_bytes=262144,
        ),
        store,
        blobs,
    )


def replace_archive(
    store: OpeningM1Store, blobs: MemoryBlobs, artifact: UUID, version: int, content: bytes
) -> str:
    """Explicit corrupt-store fixture; no production authority to mutate an archive."""
    original = store.versions[artifact, version]
    checksum = hashlib.sha256(content).hexdigest()
    blobs.data[original.object_key] = content, original.media_type
    store.versions[artifact, version] = replace(
        original, checksum=checksum, size_bytes=len(content)
    )
    return checksum


def bind_fixture_run_sources(
    f: EvaluationRunSqlFixture,
    environments: tuple[AssetVersionContract, ...],
    subject: AuthorizationSubject,
) -> None:
    """Prepare explicit employee/Suite SQL ports before running actual planning/writer code.

    This is not registry publication, deployment qualification or database evidence.
    Source environments themselves are created by the real service in the HTTP test.
    """
    c = f.history.receipt
    body = c.snapshot.model_dump(mode="json")
    body["content"]["environments"] = [r.model_dump(mode="json") for r in environments]
    nodes = body["dependency_manifest"]["nodes"]
    body["dependency_manifest"]["nodes"] = [
        n for n in nodes if n["descriptor"]["reference"]["kind"] != "connector_environment"
    ] + [
        {"descriptor": {"reference": r.model_dump(mode="json")}, "dependencies": []}
        for r in environments
    ]
    body["dependency_manifest"] = ReleaseDependencyManifest.model_validate(
        body["dependency_manifest"]
    ).model_dump(mode="json")
    body["dependency_checksum"] = payload_checksum(body["dependency_manifest"])
    snapshot = AssembledReleaseSnapshot.model_validate(body)
    checksum = payload_checksum(snapshot.model_dump(mode="json"))
    c = c.model_copy(update={"snapshot": snapshot, "checksum": checksum})
    f.history = f.history.model_copy(update={"receipt": c})
    qualified = f.inspection.qualified
    assert qualified is not None
    f.inspection = replace(
        f.inspection,
        qualified=replace(
            qualified,
            record=replace(
                qualified.record, checksum=checksum, dependency_manifest=body["dependency_manifest"]
            ),
            facts=replace(qualified.facts, checksum=checksum),
            assembled_snapshot=snapshot,
        ),
    )
    f.release_row.snapshot, f.release_row.checksum = body, checksum
    suite = f.suite.snapshot.model_copy(
        update={
            "definition": f.suite.snapshot.definition.model_copy(
                update={"environments": environments}
            )
        }
    )
    f.suite = f.suite.model_copy(
        update={"snapshot": suite, "checksum": payload_checksum(suite.model_dump(mode="json"))}
    )
    version = f.rows[SuiteVersion][0]
    version.snapshot, version.checksum = suite.model_dump(mode="json"), f.suite.checksum
    f.request_run = f.request_run.model_copy(
        update={"candidate_checksum": checksum, "suite_checksum": f.suite.checksum}
    )
    f.subject = subject
