"""Real registered handlers, SQL grants, file bytes and HTTP; formal Task/S4 is unproven."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from gridcrew_api.document_sources import DocumentSourceService
from gridcrew_api.registry_diagnostic_authority import RegistryDiagnosticAuthority
from gridcrew_application import ArtifactService, AuthorizationDenied, PlatformService
from gridcrew_application.artifacts import ArtifactStorageUnavailable, StoredObjectMetadata
from gridcrew_application.connector_targets import ConnectorTarget, ConnectorTargetCatalog
from gridcrew_application.policy import Action
from gridcrew_application.source_intents import SourceIntentService
from gridcrew_application.source_registrations import SourceRegistrationService
from gridcrew_contracts.assembly import AssetVersionContract, FrozenContract, PayloadReference
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_contracts.platform_skills import DocumentCitationInput, FileInspectionInput
from gridcrew_domain.assembly import AssetKind, AssetScope
from gridcrew_domain.registry import DeploymentBinding
from gridcrew_persistence import SqlPlatformStore
from gridcrew_persistence.artifacts import SqlArtifactStore
from gridcrew_persistence.source_intents import SqlSourceIntentStore
from gridcrew_persistence.source_reads import SqlSourceReadStore
from gridcrew_persistence.source_registrations import SqlSourceRegistrationStore
from gridcrew_tool_gateway.document_connector import ReadOnlyDocumentGateway
from gridcrew_tool_gateway.platform_tools import (
    CITATION_SKILL_BINDING,
    DOCUMENT_TOOL_BINDING,
    FILE_SKILL_BINDING,
    FILE_TOOL_BINDING,
    DiagnosticSkillGateway,
    DiagnosticSkillTools,
    DocumentReadToolGateway,
    FileInspectionGateway,
    platform_bindings,
)
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from tests.integration.m3_document_service import CONTENT, SHA, Service
from tests.integration.m3_document_service import service as service
from tests.integration.test_m2_task_delivery import INPUT_BYTES
from tests.integration.test_m3_assembly_draft_api import drafts as drafts
from tests.integration.test_m3_environment_api import connector, create, creation, facts
from tests.integration.test_m3_environment_api import environments as environments
from tests.integration.test_m3_knowledge_api import knowledge as knowledge
from tests.integration.test_m3_registry_api import Context, actor
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration


class ReadOnlyFileFixtureStore:
    """Actual file-backed object-store test port; this is not S3 compatibility evidence."""

    def __init__(self, key: str, path: Path) -> None:
        self.key, self.path = key, path
        self.reads = 0

    def get_bytes(self, key: str) -> bytes:
        assert key == self.key
        self.reads += 1
        return self.path.read_bytes()

    def put_bytes(
        self, key: str, payload: bytes, *, media_type: str, checksum: str | None = None
    ) -> None:
        raise AssertionError("read-only fixture received write")

    def copy(self, source_key: str, destination_key: str) -> None:
        raise AssertionError("unexpected copy")

    def delete(self, key: str) -> None:
        raise AssertionError("unexpected delete")

    def head(self, key: str) -> StoredObjectMetadata:
        raise AssertionError("unexpected head")


async def register(
    ctx: Context,
    binding: DeploymentBinding,
    input_type: type[FrozenContract],
    output_type: type[FrozenContract],
    dependencies: list[dict[str, Any]],
) -> dict[str, Any]:
    parent = await ctx.create("skills" if binding.kind is AssetKind.SKILL else "tools")
    base = "/api/v1/" + ("skills" if binding.kind is AssetKind.SKILL else "tools")
    response = await ctx.client.post(
        base + f"/{parent['id']}/versions",
        json={
            "expected_current_version": 0,
            "name": binding.binding_id,
            "binding_id": binding.binding_id,
            "schemas": {
                "input_schema_json": json.dumps(input_type.model_json_schema()),
                "output_schema_json": json.dumps(output_type.model_json_schema()),
                "input_schema_checksum": binding.input_schema_checksum,
                "output_schema_checksum": binding.output_schema_checksum,
            },
            "governance": {"summary": "Real installed platform handler"},
            "dependencies": dependencies,
            "reason": "register real handler",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    snapshot = body["snapshot"]
    return {
        "reference": {
            "kind": snapshot["kind"],
            "object_id": snapshot["object_id"],
            "scope": snapshot["scope"],
            "version": snapshot["version"],
            "checksum": body["checksum"],
            "schema_version": 1,
        },
        **{
            key: snapshot["definition"][key]
            for key in (
                "binding_id",
                "implementation_digest",
                "input_schema_checksum",
                "output_schema_checksum",
            )
        },
    }


@dataclass
class HandlerContext:
    ctx: Context
    gateway: DiagnosticSkillGateway
    file_skill: AssetVersionContract
    citation_skill: AssetVersionContract
    file_request: FileInspectionInput
    store: ReadOnlyFileFixtureStore
    service: Service
    connector: AssetVersionContract
    environment: AssetVersionContract


@pytest.fixture
async def handlers(
    environments: Context, service: Service, tmp_path: Path
) -> AsyncIterator[HandlerContext]:
    from gridcrew_contracts.document_connector import DocumentReadOutput
    from gridcrew_contracts.platform_skills import (
        DocumentCitationOutput,
        FileInspectionOutput,
        FileVerificationOutput,
    )

    ctx = environments
    runtime = ctx.app.state.runtime
    source = await connector(ctx)
    runtime.connector_environments._targets = ConnectorTargetCatalog(
        (ConnectorTarget("live.v1", AssetScope(ctx.ids["tenant"]), service.origin),)
    )
    body = creation(ctx, source)
    body["target_key"] = "live.v1"
    env = await create(ctx, body)
    bindings = {value.binding_id: value for value in platform_bindings()}
    file_tool = await register(
        ctx, bindings[FILE_TOOL_BINDING], FileInspectionInput, FileInspectionOutput, []
    )
    doc_tool = await register(
        ctx, bindings[DOCUMENT_TOOL_BINDING], DocumentReadInput, DocumentReadOutput, [source]
    )
    file_skill = await register(
        ctx, bindings[FILE_SKILL_BINDING], FileInspectionInput, FileVerificationOutput, [file_tool]
    )
    cite_skill = await register(
        ctx,
        bindings[CITATION_SKILL_BINDING],
        DocumentCitationInput,
        DocumentCitationOutput,
        [doc_tool],
    )
    async with ctx.engine.begin() as connection:
        ctx.actors["handler_reader"], ctx.assignments["handler_reader"] = await actor(
            connection,
            ctx.ids,
            (
                Action.SKILL_READ.value,
                Action.TOOL_READ.value,
                Action.CONNECTOR_READ.value,
                Action.ARTIFACT_READ.value,
                Action.ARTIFACT_DOWNLOAD.value,
            ),
        )
        source_row = (
            await connection.execute(
                text(
                    "SELECT object_key,checksum FROM artifact_versions "
                    "WHERE tenant_id=:tenant AND artifact_id=:artifact AND version=1"
                ),
                ctx.ids,
            )
        ).one()
    path = tmp_path / "source.txt"
    path.write_bytes(INPUT_BYTES)
    store = ReadOnlyFileFixtureStore(source_row.object_key, path)
    artifacts = ArtifactService(
        runtime.authorization,
        SqlArtifactStore.from_engine(ctx.engine),
        store,
        environment="test",
        max_upload_bytes=65536,
    )
    authority = RegistryDiagnosticAuthority(
        runtime.authorization, runtime.registry, runtime.connector_environments
    )
    runtime.document_source_gateway = ReadOnlyDocumentGateway(authority)
    runtime.document_sources = DocumentSourceService(
        authority,
        runtime.document_source_gateway,
        SqlSourceReadStore.from_engine(ctx.engine),
        runtime.connector_environments,
    )
    toolset = DiagnosticSkillTools(
        ctx.selected,
        FileInspectionGateway(authority, artifacts),
        AssetVersionContract.model_validate(file_tool["reference"]),
        DocumentReadToolGateway(authority, ReadOnlyDocumentGateway(authority)),
        AssetVersionContract.model_validate(doc_tool["reference"]),
        AssetVersionContract.model_validate(source["reference"]),
        AssetVersionContract.model_validate(env["reference"]),
        "native.read." + uuid4().hex,
    )
    yield HandlerContext(
        ctx,
        DiagnosticSkillGateway(authority, toolset),
        AssetVersionContract.model_validate(file_skill["reference"]),
        AssetVersionContract.model_validate(cite_skill["reference"]),
        FileInspectionInput(
            artifact=PayloadReference(
                artifact_id=ctx.ids["artifact"], artifact_version=1, checksum=source_row.checksum
            ),
            expected_media_type="text/plain",
            expected_size_bytes=len(INPUT_BYTES),
        ),
        store,
        service,
        AssetVersionContract.model_validate(source["reference"]),
        AssetVersionContract.model_validate(env["reference"]),
    )


async def test_source_api_persists_metadata_and_audit_without_task_or_registry_mutations(
    handlers: HandlerContext,
) -> None:
    h = handlers
    from tests.integration.m3_document_service import SHA

    async def observed_facts() -> tuple[dict[str, list[str]], int, int]:
        business: dict[str, list[str]] = {}
        async with h.ctx.engine.connect() as connection:
            for table in (
                "connectors",
                "connector_versions",
                "connector_environments",
                "connector_environment_bindings",
                "employee_releases",
                "tasks",
                "temporal_dispatch_records",
            ):
                rows = await connection.execute(
                    text(
                        f'SELECT row_to_json(t)::text FROM "{table}" t WHERE tenant_id=:tenant'  # noqa: S608 -- fixed identifiers
                    ),
                    {"tenant": h.ctx.ids["tenant"]},
                )
                business[table] = sorted(rows.scalars())
            audits = await connection.scalar(
                text("SELECT count(*) FROM audit_events WHERE tenant_id=:tenant"),
                {"tenant": h.ctx.ids["tenant"]},
            )
            events = await connection.scalar(
                text("SELECT count(*) FROM outbox_events WHERE tenant_id=:tenant"),
                {"tenant": h.ctx.ids["tenant"]},
            )
        return business, int(audits or 0), int(events or 0)

    payload = {
        "purpose": "registry_diagnostic",
        "operation_key": "native.source." + uuid4().hex,
        "connector": h.connector.model_dump(mode="json"),
        "environment": h.environment.model_dump(mode="json"),
        "input": {"document_key": "document.v1", "document_version": 1, "expected_checksum": SHA},
    }
    before = await observed_facts()
    count = len(h.service.journal)
    response = await h.ctx.client.post("/api/v1/connector-document-reads", json=payload)
    assert response.status_code == 200, response.text
    assert response.json()["checksum"] == SHA and len(h.service.journal) == count + 1
    read_id = response.headers["X-GridCrew-Source-Read-ID"]
    metadata = await h.ctx.client.get(f"/api/v1/connector-document-reads/{read_id}")
    assert (
        metadata.status_code == 200
        and metadata.json()["receipt_id"] == response.json()["receipt_id"]
    )
    assert "content_base64" not in metadata.text
    current = await observed_facts()
    assert current[0] == before[0]
    assert current[1:] == (before[1] + 1, before[2] + 1)
    async with h.ctx.engine.connect() as connection:
        transaction = await connection.begin()
        for statement in (
            "UPDATE connector_source_reads SET operation_key='changed' WHERE id=:id",
            "DELETE FROM connector_source_reads WHERE id=:id",
        ):
            with pytest.raises(DBAPIError, match="immutable"):
                async with connection.begin_nested():
                    await connection.execute(text(statement), {"id": UUID(read_id)})
        await transaction.rollback()
    after = await facts(h.ctx)
    h.ctx.selected = h.ctx.actors["handler_reader"]
    denied = await h.ctx.client.post("/api/v1/connector-document-reads", json=payload)
    assert denied.status_code == 403 and len(h.service.journal) == count + 1
    assert (
        await h.ctx.client.get(f"/api/v1/connector-document-reads/{read_id}")
    ).status_code == 404
    assert await facts(h.ctx) == after


async def test_source_association_uses_real_metadata_bytes_fk_and_one_transaction(
    handlers: HandlerContext,
    tmp_path: Path,
) -> None:
    """Prepared native case with file-backed storage, not S3 upload compatibility proof."""
    h, ctx = handlers, handlers.ctx
    async with ctx.engine.begin() as connection:
        writer, _ = await actor(
            connection,
            ctx.ids,
            tuple(
                a.value
                for a in (
                    Action.CONNECTOR_READ,
                    Action.CONNECTOR_TEST,
                    Action.WORKSPACE_READ,
                    Action.ARTIFACT_CREATE,
                    Action.ARTIFACT_READ,
                    Action.ARTIFACT_DOWNLOAD,
                    Action.EVIDENCE_READ,
                    Action.EVIDENCE_CREATE,
                    Action.ARTIFACT_EVIDENCE_LINK,
                )
            ),
        )
        await connection.execute(
            text(
                "INSERT INTO artifact_versions (tenant_id,artifact_id,version,object_key,checksum,"
                "size_bytes,media_type,storage_status,scan_status,created_by) VALUES "
                "(:tenant,:artifact,2,:key,:sha,:size,'text/plain','available','clean',:actor)"
            ),
            {
                "tenant": ctx.ids["tenant"],
                "artifact": ctx.ids["artifact"],
                "key": "source-native/" + uuid4().hex,
                "sha": SHA,
                "size": len(CONTENT),
                "actor": writer.principal_id,
            },
        )
        key = await connection.scalar(
            text(
                "SELECT object_key FROM artifact_versions WHERE tenant_id=:tenant "
                "AND artifact_id=:artifact AND version=2"
            ),
            {"tenant": ctx.ids["tenant"], "artifact": ctx.ids["artifact"]},
        )
    assert isinstance(key, str)
    path = tmp_path / "source-native.txt"
    path.write_bytes(CONTENT)
    runtime = ctx.app.state.runtime
    artifacts = ArtifactService(
        runtime.authorization,
        SqlArtifactStore.from_engine(ctx.engine),
        ReadOnlyFileFixtureStore(key, path),
        environment="test",
        max_upload_bytes=65536,
    )
    runtime.source_registrations = SourceRegistrationService(
        runtime.authorization,
        runtime.document_sources,
        artifacts,
        SqlSourceRegistrationStore.from_engine(ctx.engine),
    )
    runtime.source_intents = SourceIntentService(
        runtime.authorization,
        runtime.document_sources,
        PlatformService(runtime.authorization, SqlPlatformStore.from_engine(ctx.engine)),
        artifacts,
        runtime.source_registrations,
        SqlSourceIntentStore.from_engine(ctx.engine),
    )
    runtime.artifacts = artifacts
    ctx.selected = writer
    source_response = await ctx.client.post(
        "/api/v1/connector-document-reads",
        json={
            "operation_key": "native.provenance." + uuid4().hex,
            "connector": h.connector.model_dump(mode="json"),
            "environment": h.environment.model_dump(mode="json"),
            "input": {
                "document_key": "document.v1",
                "document_version": 1,
                "expected_checksum": SHA,
            },
        },
    )
    assert source_response.status_code == 200, source_response.text
    read_id = source_response.headers["X-GridCrew-Source-Read-ID"]
    intent_key = "native.intent." + uuid4().hex
    intent_body = {
        "operation_key": intent_key,
        "source_read_id": read_id,
        "workspace_id": str(ctx.ids["workspace"]),
        "business_key": "source-intent-" + uuid4().hex,
        "title": "Native intent fixture",
    }
    intent_response = await ctx.client.post("/api/v1/connector-source-intents", json=intent_body)
    assert intent_response.status_code == 200, intent_response.text
    intent_id = intent_response.json()["id"]
    assert (
        await ctx.client.post("/api/v1/connector-source-intents", json=intent_body)
    ).json() == intent_response.json()
    progress = await ctx.client.get(f"/api/v1/connector-source-intents/{intent_id}")
    assert (
        progress.status_code == 200
        and progress.json()["artifact"] is None
        and progress.json()["upload"] is None
    )
    created = await ctx.client.post(
        "/api/v1/artifacts",
        json={k: intent_body[k] for k in ("workspace_id", "business_key", "title")},
        headers={"Idempotency-Key": intent_key + ".artifact"},
    )
    assert created.status_code == 201, created.text
    progress = await ctx.client.get(f"/api/v1/connector-source-intents/{intent_id}")
    assert progress.status_code == 200 and progress.json()["artifact"]["id"] == created.json()["id"]
    assert progress.json()["upload"] is None
    async with ctx.engine.connect() as connection:
        transaction = await connection.begin()
        with pytest.raises(DBAPIError, match="immutable"):
            async with connection.begin_nested():
                await connection.execute(
                    text("UPDATE connector_source_intents SET title='changed' WHERE id=:id"),
                    {"id": UUID(intent_id)},
                )
        await transaction.rollback()
    payload = {
        "source_read_id": read_id,
        "artifact": {
            "artifact_id": str(ctx.ids["artifact"]),
            "artifact_version": 2,
            "checksum": SHA,
        },
    }
    first = await ctx.client.post("/api/v1/connector-source-registrations", json=payload)
    assert first.status_code == 200, first.text
    repeated = await ctx.client.post("/api/v1/connector-source-registrations", json=payload)
    assert repeated.json() == first.json()
    evidence = await ctx.client.get(f"/api/v1/evidence/{first.json()['evidence_id']}")
    assert (
        evidence.status_code == 200
        and evidence.json()["source_kind"] == "connector_diagnostic_read"
    )
    assert evidence.json()["verification_details"]["source_read_id"] == read_id
    assert evidence.json()["checksum"] == SHA
    async with ctx.engine.connect() as connection:
        transaction = await connection.begin()
        for statement in (
            "UPDATE connector_source_registrations SET checksum=:sha WHERE id=:id",
            "DELETE FROM connector_source_registrations WHERE id=:id",
        ):
            with pytest.raises(DBAPIError, match="immutable"):
                async with connection.begin_nested():
                    await connection.execute(
                        text(statement), {"id": UUID(first.json()["id"]), "sha": "0" * 64}
                    )
        assert (
            await connection.scalar(
                text(
                    "SELECT count(*) FROM connector_source_registrations WHERE tenant_id=:tenant "
                    "AND source_read_id=:read"
                ),
                {"tenant": ctx.ids["tenant"], "read": UUID(read_id)},
            )
            == 1
        )
        await transaction.rollback()
    ctx.selected = ctx.actors["handler_reader"]
    assert (
        await ctx.client.get(f"/api/v1/connector-source-registrations/{first.json()['id']}")
    ).status_code == 404


async def test_registered_skills_execute_real_file_and_http_results(
    handlers: HandlerContext,
) -> None:
    value = handlers
    ctx = value.ctx
    verified = await value.gateway.verify_file(ctx.selected, value.file_skill, value.file_request)
    assert (
        verified.size_bytes == len(INPUT_BYTES)
        and verified.line_count == 2
        and value.store.reads == 1
    )
    citation = await value.gateway.cite_document(
        ctx.selected,
        value.citation_skill,
        DocumentCitationInput(
            document=DocumentReadInput(
                document_key="document.v1", document_version=1, expected_checksum=SHA
            ),
            start_line=1,
            end_line=1,
        ),
    )
    assert citation.excerpt == CONTENT.decode().strip() and citation.checksum == SHA
    assert citation.receipt_id.int != 0 and len(value.service.journal) == 1


async def test_current_skill_test_permission_denial_performs_zero_io(
    handlers: HandlerContext,
) -> None:
    value = handlers
    ctx = value.ctx
    subject = ctx.actors["handler_reader"]
    with pytest.raises(AuthorizationDenied):
        await value.gateway.verify_file(subject, value.file_skill, value.file_request)
    assert value.store.reads == 0 and value.service.journal == []


async def test_corrupt_actual_source_bytes_never_become_verified_result(
    handlers: HandlerContext,
) -> None:
    value = handlers
    value.store.path.write_bytes(b"corrupt actual source")
    with pytest.raises(ArtifactStorageUnavailable):
        await value.gateway.verify_file(value.ctx.selected, value.file_skill, value.file_request)
    assert value.store.reads == 1


async def test_skill_registration_requires_actual_tool_dependency(environments: Context) -> None:
    from gridcrew_contracts.platform_skills import FileVerificationOutput

    ctx = environments
    binding = next(v for v in platform_bindings() if v.binding_id == FILE_SKILL_BINDING)
    parent = await ctx.create("skills")
    response = await ctx.client.post(
        f"/api/v1/skills/{parent['id']}/versions",
        json={
            "expected_current_version": 0,
            "name": "No dependency",
            "binding_id": binding.binding_id,
            "schemas": {
                "input_schema_json": json.dumps(FileInspectionInput.model_json_schema()),
                "output_schema_json": json.dumps(FileVerificationOutput.model_json_schema()),
                "input_schema_checksum": binding.input_schema_checksum,
                "output_schema_checksum": binding.output_schema_checksum,
            },
            "governance": {"summary": "Reject empty required closure"},
            "reason": "negative dependency test",
        },
        headers={"If-Match": "1", "Idempotency-Key": uuid4().hex},
    )
    assert response.status_code == 422, response.text
    async with ctx.engine.connect() as connection:
        assert (
            await connection.scalar(
                text(
                    "SELECT count(*) FROM skill_versions WHERE tenant_id=:tenant AND object_id=:id"
                ),
                {"tenant": ctx.ids["tenant"], "id": parent["id"]},
            )
            == 0
        )
