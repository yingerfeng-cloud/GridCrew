"""Production file Gateway/M1 service/publisher with explicit SQL/native/blob boundaries.

No hand-seeded Tool result, result Evidence or result link is used by this fixture.
M1 persistence and object storage are in-memory test boundaries, not native acceptance.
"""

import hashlib
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID, uuid4, uuid5

import pytest
from gridcrew_application import (
    ActorContext,
    ArtifactRecord,
    ArtifactService,
    AuthorizationRequest,
    MutationMetadata,
    ResourceAttributes,
    ResourceScope,
    policy_checksum,
)
from gridcrew_application.artifacts import (
    ArtifactObjectStore,
    ArtifactStore,
    ArtifactUploadRecord,
    ArtifactVersionRecord,
    EvidenceRecord,
    ValidatedArtifactUpload,
)
from gridcrew_application.task_file_tools import FileToolRequest
from gridcrew_contracts.task_agent import TaskAgentNestedToolRequest
from gridcrew_domain.assembly import AssetKind
from gridcrew_persistence.capability_attempts import SqlCapabilityAttempts
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.file_tool_authorizations import SqlFileToolReadAuthorizations
from gridcrew_persistence.file_tool_dispatches import SqlFileToolDispatches
from gridcrew_persistence.file_tool_results import SqlFileToolResults
from gridcrew_persistence.models import Evidence
from gridcrew_persistence.selected_permissions import require_current_action
from gridcrew_tool_gateway.platform_tools import (
    FILE_TOOL_BINDING,
    TaskFileInspectionGateway,
    platform_bindings,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_capability_calls import ACTIONS, CallFixture, call_fixture


@dataclass(frozen=True)
class Metadata:
    size_bytes: int
    media_type: str
    checksum: str


class MemoryBlobs:
    def __init__(self) -> None:
        self.data: dict[str, tuple[bytes, str]] = {}
        self.reads: list[tuple[str, int | None]] = []
        self.fail: str | None = None

    def put_bytes(
        self, key: str, payload: bytes, *, media_type: str, checksum: str | None = None
    ) -> None:
        if self.fail == "put":
            raise OSError("synthetic.blob.put")
        assert checksum == hashlib.sha256(payload).hexdigest()
        self.data[key] = payload, media_type

    def copy(self, source_key: str, destination_key: str) -> None:
        self.data[destination_key] = self.data[source_key]

    def head(self, key: str) -> Metadata:
        data, media = self.data[key]
        return Metadata(len(data), media, hashlib.sha256(data).hexdigest())

    def get_bytes(self, key: str) -> bytes:
        self.reads.append((key, None))
        return self.data[key][0]

    def get_bytes_bounded(self, key: str, max_bytes: int) -> bytes:
        self.reads.append((key, max_bytes))
        if self.fail == "read":
            raise OSError("synthetic.blob.read")
        value = self.data[key][0]
        assert len(value) <= max_bytes
        return value

    def delete(self, key: str) -> None:
        self.data.pop(key, None)


class MemoryArtifacts:
    def __init__(self, f: CallFixture) -> None:
        self.f = f
        self.artifacts: dict[UUID, ArtifactRecord] = {}
        self.versions: dict[tuple[UUID, int], ArtifactVersionRecord] = {}
        self.uploads: dict[UUID, ArtifactUploadRecord] = {}
        self.idempotency: dict[str, tuple[str, UUID]] = {}
        c = f.f.request.decision.inputs.context
        assert c.scope.organization_id is not None and c.scope.workspace_id is not None
        for ref, source in zip(f.f.f.d.m.references, f.f.f.d.m.sources, strict=True):
            self.artifacts[ref.artifact_id] = ArtifactRecord(
                ref.artifact_id,
                c.scope.tenant_id,
                c.scope.organization_id,
                c.scope.workspace_id,
                "synthetic-input-" + ref.artifact_id.hex,
                "Synthetic input",
                "active",
                ref.artifact_version,
                1,
            )
            self.versions[ref.artifact_id, ref.artifact_version] = ArtifactVersionRecord(
                ref.artifact_id,
                ref.artifact_version,
                "input/" + ref.artifact_id.hex,
                ref.checksum,
                source.size_bytes,
                source.media_type,
                "available",
                "not_scanned",
                c.actor_principal_id,
            )

    async def workspace_organization(self, tenant_id: UUID, workspace_id: UUID) -> UUID:
        task = self.f.f.f.task
        assert (tenant_id, workspace_id) == (task.tenant_id, task.workspace_id)
        return task.organization_id

    async def get_artifact(self, tenant_id: UUID, artifact_id: UUID) -> ArtifactRecord | None:
        assert tenant_id == self.f.f.f.task.tenant_id
        return self.artifacts.get(artifact_id)

    async def create_artifact(
        self,
        *,
        context: ActorContext,
        workspace_id: UUID,
        business_key: str,
        title: str,
        metadata: MutationMetadata,
    ) -> ArtifactRecord:
        if metadata.idempotency_key in self.idempotency:
            digest, identity = self.idempotency[metadata.idempotency_key]
            assert digest == metadata.request_digest
            return self.artifacts[identity]
        identity = uuid5(context.tenant_id, metadata.idempotency_key)
        self.artifacts[identity] = ArtifactRecord(
            identity,
            context.tenant_id,
            self.f.f.f.task.organization_id,
            workspace_id,
            business_key,
            title,
            "active",
            None,
            1,
        )
        self.idempotency[metadata.idempotency_key] = metadata.request_digest, identity
        return self.artifacts[identity]

    async def list_versions(
        self, tenant_id: UUID, artifact_id: UUID
    ) -> tuple[ArtifactVersionRecord, ...]:
        assert tenant_id == self.f.f.f.task.tenant_id
        return tuple(v for (i, _), v in self.versions.items() if i == artifact_id)

    async def get_version(
        self, tenant_id: UUID, artifact_id: UUID, version: int
    ) -> ArtifactVersionRecord | None:
        assert tenant_id == self.f.f.f.task.tenant_id
        return self.versions.get((artifact_id, version))

    async def get_evidence(self, tenant_id: UUID, evidence_id: UUID) -> EvidenceRecord | None:
        row = next(
            (
                r
                for r in self.f.f.rows.get(Evidence, [])
                if r.id == evidence_id and r.tenant_id == tenant_id
            ),
            None,
        )
        if row is None:
            return None
        return EvidenceRecord(*(getattr(row, name) for name in EvidenceRecord.__dataclass_fields__))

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
            previous = self.uploads[operation_id]
            assert previous.request_digest == metadata.request_digest
            return previous
        now = datetime.now(UTC)
        version = ArtifactVersionRecord(
            artifact_id,
            1,
            final_key_prefix + "/1/output.json",
            upload.checksum,
            upload.size_bytes,
            upload.media_type,
            "pending",
            "not_scanned",
            context.principal_id,
        )
        evidence = EvidenceRecord(
            uuid4(),
            context.tenant_id,
            self.f.f.f.task.organization_id,
            self.f.f.f.task.workspace_id,
            "artifact_upload",
            "software.m1-upload-boundary",
            None,
            None,
            now,
            upload.checksum,
            "unverified",
            {},
            1,
            context.principal_id,
            context.correlation_id,
            context.trace_id,
            now,
        )
        value = ArtifactUploadRecord(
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
        self.uploads[operation_id] = value
        return value

    async def complete_upload(
        self, *, context: ActorContext, operation_id: UUID, expected_checksum: str
    ) -> ArtifactUploadRecord:
        value = self.uploads[operation_id]
        assert (
            value.actor_id == context.principal_id
            and value.artifact_version.checksum == expected_checksum
        )
        version = replace(
            value.artifact_version, storage_status="available", scan_status="not_scanned"
        )
        artifact = replace(value.artifact, current_version=1)
        self.artifacts[artifact.id] = artifact
        self.versions[artifact.id, 1] = version
        value = replace(value, artifact=artifact, artifact_version=version, state="committed")
        self.uploads[operation_id] = value
        return value


def authorize_file_policy_reads(f: CallFixture) -> None:
    """Retain policy storage doubles but execute their real current IAM checks."""
    policies = f.f.f.d.policies
    policy_object = policies.get_object.return_value
    original_version = policies.get_version.side_effect

    async def authorized_object(subject: Any, kind: AssetKind, identity: Any) -> Any:
        assert kind is AssetKind.DATA_SCOPE_POLICY and identity == policy_object.id
        await require_current_action(
            f.f.f.authorization,
            subject,
            AuthorizationRequest(
                "data_scope_policy:read",
                "data_scope_policy",
                identity,
                ResourceScope(
                    policy_object.tenant_id,
                    policy_object.organization_id,
                    policy_object.workspace_id,
                ),
            ),
            ResourceAttributes(policy_object.owner_principal_id, policy_object.status),
        )
        return policy_object

    async def authorized_version(*args: Any) -> Any:
        if args[1] is AssetKind.DATA_SCOPE_POLICY:
            await authorized_object(*args[:3])
        return await original_version(*args)

    policies.get_object.side_effect = authorized_object
    policies.get_version.side_effect = authorized_version


class FileResultFixture:
    def __init__(self, f: CallFixture) -> None:
        self.f = f
        self.blobs, self.store = MemoryBlobs(), MemoryArtifacts(f)
        for ref, source in zip(f.f.f.d.m.references, f.f.f.d.m.sources, strict=True):
            key = self.store.versions[ref.artifact_id, ref.artifact_version].object_key
            self.blobs.data[key] = source.content, source.media_type
        self.artifacts = ArtifactService(
            f.f.f.authorization,
            cast(ArtifactStore, self.store),
            cast(ArtifactObjectStore, self.blobs),
            environment="test",
            max_upload_bytes=131072,
        )
        f.checks._artifacts = self.artifacts
        sessions = cast(async_sessionmaker[AsyncSession], f.f)
        self.outputs = SqlTaskCapabilityOutputs(
            sessions,
            f.f.writer,
            f.checks._registry,
            f.checks._policies,
            self.artifacts,
            f.f.f.d.contracts,
        )
        f.checks._outputs = self.outputs
        self.attempts = SqlCapabilityAttempts(sessions, f.f.writer, f.f, f.nested)
        binding = next(b for b in platform_bindings() if b.binding_id == FILE_TOOL_BINDING)
        self.dispatches = SqlFileToolDispatches(
            sessions,
            f.checks,
            self.attempts,
            f.f,
            binding,
            authorizations=SqlFileToolReadAuthorizations(
                sessions, f.f.f.authorization, f.f.f.collector, self.blobs, environment="test"
            ),
        )
        self.publisher = SqlFileToolResults(
            sessions,
            self.dispatches,
            f.f.f.authorization,
            f.f.f.collector,
            self.artifacts,
            self.outputs,
        )
        self.gateway = TaskFileInspectionGateway(self.dispatches, self.artifacts)
        self.request: FileToolRequest = f.f.request


async def file_result_fixture(
    monkeypatch: pytest.MonkeyPatch,
    *,
    nested: bool = False,
    timeout_seconds: int | None = None,
    dependent: bool = False,
    prepare_parent: bool = True,
) -> FileResultFixture:
    f = await call_fixture(
        monkeypatch,
        tool=not nested,
        selected_actions=(*ACTIONS, "evidence:read", "execution:read"),
        timeout_seconds=timeout_seconds,
        dependent=dependent,
    )
    f.f.f.task.requester_principal_id = f.f.f.original_actor.principal_id
    authorize_file_policy_reads(f)
    # Explicit current collector role fixture, never a production role grant.
    actions = (
        "artifact:create",
        "artifact:create_version",
        "artifact:read",
        "artifact:download",
        "artifact_evidence:link",
        "evidence:create",
        "evidence:read",
        "execution:read",
    )
    f.f.f.grants = (
        replace(
            f.f.f.policy,
            actions=actions,
            checksum=policy_checksum(effect="allow", actions=actions, conditions={}),
        ),
    )
    result = FileResultFixture(f)
    if nested:
        if prepare_parent:
            await f.f.writer.register(f.f.request)
            await result.attempts.admit(f.f.request)
        result.request = TaskAgentNestedToolRequest(parent=f.f.request, tool=f.f.f.d.tool)
    return result
