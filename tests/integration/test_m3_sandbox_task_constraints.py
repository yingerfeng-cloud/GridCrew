"""Native sandbox fact constraints; collection is not PostgreSQL execution evidence."""

import json
from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from gridcrew_application import ActorContext, AuthenticationMethod
from gridcrew_application.artifacts import ArtifactDownload
from gridcrew_application.evaluation_catalog import PRESET_CHECKSUM, evaluation_preset
from gridcrew_application.evaluation_dataset_inputs import case_input_for_dataset
from gridcrew_application.evaluation_request_inputs import synthetic_request_manifest
from gridcrew_application.sandbox_tasks import SandboxTaskAuthorization, SandboxTaskSource
from gridcrew_contracts.assembly import AssetVersionContract, PayloadReference
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot, AssemblyCandidateView
from gridcrew_contracts.evaluation_datasets import (
    EvaluationDatasetSnapshot,
    EvaluationDatasetVersionView,
    EvaluationDatasetView,
    VerifiedEvaluationFixture,
)
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition
from gridcrew_contracts.sandbox_tasks import (
    CreateSandboxTaskRequest,
    SandboxDatasetPin,
    SandboxInputCopy,
    sandbox_task_identity,
)
from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.assembly_models import (
    EmployeeEvaluationContext,
    EmployeeReleaseEvaluationBinding,
)
from gridcrew_persistence.evaluation_dataset_models import (
    DatasetFixture,
    DatasetVersion,
    EvaluationDataset,
)
from gridcrew_persistence.evaluation_run_models import EvaluationCaseInput
from gridcrew_persistence.model_budget_models import ModelBudgetPool
from gridcrew_persistence.models import (
    Artifact,
    ArtifactEvidenceLink,
    ArtifactVersion,
    Evidence,
    Principal,
    ServiceIdentity,
    TenantMembership,
    Workspace,
)
from gridcrew_persistence.sandbox_tasks import SqlSandboxTasks
from gridcrew_persistence.source_read_models import ConnectorSourceRead, ConnectorSourceRegistration
from sqlalchemy import insert, text, update
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncConnection, async_sessionmaker

from tests.integration.test_m3_assembly_draft_api import drafts as drafts
from tests.integration.test_m3_assembly_migrations import candidate_body, insert_candidate
from tests.integration.test_m3_environment_api import connector, create, creation
from tests.integration.test_m3_environment_api import environments as environments
from tests.integration.test_m3_knowledge_api import knowledge as knowledge
from tests.integration.test_m3_model_budget import (
    isolated_budget_database as isolated_budget_database,
)
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context
from tests.integration.test_m3_runtime_policy_api import policy_context as policy_context

pytestmark = pytest.mark.integration


async def _artifact_metadata(
    connection: AsyncConnection,
    ids: dict[str, UUID],
    workspace: UUID,
    content: bytes,
    checksum: str,
    media_type: str,
) -> PayloadReference:
    """Native SQL fixture metadata, deliberately no object-store/provider acceptance claim."""
    identity = uuid4()
    await connection.execute(
        insert(Artifact).values(
            id=identity,
            tenant_id=ids["tenant"],
            workspace_id=workspace,
            business_key=f"sandbox-sql-{identity.hex}",
            title="Native sandbox SQL input",
            status="active",
            version=1,
            current_version=None,
            created_by=ids["owner"],
            updated_by=ids["owner"],
        )
    )
    await connection.execute(
        insert(ArtifactVersion).values(
            tenant_id=ids["tenant"],
            artifact_id=identity,
            version=1,
            object_key=f"sandbox-sql-fixture/{identity}/1",
            checksum=checksum,
            size_bytes=len(content),
            media_type=media_type,
            storage_status="available",
            scan_status="clean",
            created_by=ids["owner"],
        )
    )
    await connection.execute(
        update(Artifact).where(Artifact.id == identity).values(current_version=1)
    )
    return PayloadReference(artifact_id=identity, artifact_version=1, checksum=checksum)


async def _dataset_source_metadata(
    connection: AsyncConnection,
    ids: dict[str, UUID],
    connector_ref: AssetVersionContract,
    environment_ref: AssetVersionContract,
) -> tuple[VerifiedEvaluationFixture, ...]:
    """Seed all twenty real FK/trigger graphs using declared synthetic SQL receipt vectors."""
    fixtures = []
    for fixture in evaluation_preset().fixtures:
        now, read_id, evidence_id, link_id, registration_id = (
            datetime.now(UTC),
            uuid4(),
            uuid4(),
            uuid4(),
            uuid4(),
        )
        ref = await _artifact_metadata(
            connection,
            ids,
            ids["workspace"],
            fixture.content_utf8.encode(),
            fixture.checksum,
            fixture.media_type,
        )
        read = SourceReadView(
            id=read_id,
            tenant_id=ids["tenant"],
            actor_id=ids["owner"],
            operation_key=f"sandbox.sql.source.{read_id}",
            connector=connector_ref,
            environment=environment_ref,
            input=DocumentReadInput(
                document_key=fixture.fixture_key,
                document_version=fixture.version,
                expected_checksum=fixture.checksum,
            ),
            request_checksum=payload_checksum({"fixture": fixture.fixture_key}),
            response_checksum=payload_checksum({"checksum": fixture.checksum}),
            receipt_id=uuid4(),
            service_version="gridcrew.synthetic-document-service.v1",
            media_type=fixture.media_type,
            size_bytes=fixture.byte_length,
            data_time=now,
            observed_at=now,
        )
        await connection.execute(
            insert(ConnectorSourceRead).values(
                id=read_id,
                tenant_id=ids["tenant"],
                actor_id=ids["owner"],
                connector_id=connector_ref.object_id,
                connector_version=connector_ref.version,
                environment_id=environment_ref.object_id,
                environment_version=environment_ref.version,
                operation_key=read.operation_key,
                request_checksum=read.request_checksum,
                response_checksum=read.response_checksum,
                observed_at=now,
                snapshot=read.model_dump(mode="json"),
            )
        )
        await connection.execute(
            insert(Evidence).values(
                id=evidence_id,
                tenant_id=ids["tenant"],
                organization_id=ids["organization"],
                workspace_id=ids["workspace"],
                source_kind="connector_diagnostic_read",
                source=f"connector-source-read:{read_id}",
                request_id=str(read.receipt_id),
                service_or_model_version=read.service_version,
                data_time=now,
                checksum=fixture.checksum,
                verification_status="verified",
                verification_details={
                    "source_read_id": str(read_id),
                    "request_checksum": read.request_checksum,
                    "response_checksum": read.response_checksum,
                },
                schema_version=1,
                actor_id=ids["owner"],
                correlation_id="sandbox-native-sql",
                trace_id="a" * 32,
            )
        )
        await connection.execute(
            insert(ArtifactEvidenceLink).values(
                id=link_id,
                tenant_id=ids["tenant"],
                artifact_id=ref.artifact_id,
                artifact_version=1,
                evidence_id=evidence_id,
                relation_type="source",
                status="active",
                created_by=ids["owner"],
            )
        )
        await connection.execute(
            insert(ConnectorSourceRegistration).values(
                id=registration_id,
                tenant_id=ids["tenant"],
                actor_id=ids["owner"],
                source_read_id=read_id,
                artifact_id=ref.artifact_id,
                artifact_version=1,
                checksum=fixture.checksum,
                evidence_id=evidence_id,
                link_id=link_id,
                created_at=now,
            )
        )
        fixtures.append(
            VerifiedEvaluationFixture(
                fixture_key=fixture.fixture_key,
                source_version=fixture.version,
                source_registration_id=registration_id,
                artifact=ref,
                evidence_id=evidence_id,
                source_read_id=read_id,
                checksum=fixture.checksum,
                size_bytes=fixture.byte_length,
                media_type=fixture.media_type,
                data_time=now,
            )
        )
    return tuple(fixtures)


async def test_complete_sandbox_task_commits_with_both_purpose_and_deferred_source_guards(
    environments: Context,
) -> None:
    """Actual whole PostgreSQL commit, with complete Dataset FKs; no model/HTTP/bytes claim."""
    ctx, ids = environments, environments.ids
    dep = await connector(ctx)
    env_request = creation(ctx, dep)
    env_request["metadata"]["organization_id"] = None
    env = await create(ctx, env_request)
    connector_ref = AssetVersionContract.model_validate(dep["reference"])
    environment_ref = AssetVersionContract.model_validate(env["reference"])
    target, principal, evaluation_context, dataset_id = uuid4(), uuid4(), uuid4(), uuid4()
    now = datetime.now(UTC)
    async with ctx.engine.begin() as connection:
        body = await candidate_body(connection, ids)
        release = await insert_candidate(connection, ids, body)
        await connection.execute(
            insert(Workspace).values(
                id=target,
                tenant_id=ids["tenant"],
                organization_id=ids["organization"],
                business_key=f"sandbox-native-{target.hex}",
                name="Native SQL sandbox",
                created_by=ids["owner"],
                updated_by=ids["owner"],
            )
        )
        await connection.execute(
            insert(Principal).values(
                id=principal,
                actor_type="service",
                status="active",
                display_name="Native SQL sandbox actor",
            )
        )
        await connection.execute(
            insert(TenantMembership).values(
                tenant_id=ids["tenant"],
                principal_id=principal,
                created_by=ids["owner"],
                updated_by=ids["owner"],
            )
        )
        await connection.execute(
            insert(ServiceIdentity).values(
                tenant_id=ids["tenant"],
                principal_id=principal,
                business_key=f"sandbox-native-{principal.hex}",
                credential_ref=f"internal:sandbox-sql:{principal}",
                purpose="Native SQL fixture only",
                created_by=ids["owner"],
                updated_by=ids["owner"],
            )
        )
        await connection.execute(
            insert(EmployeeEvaluationContext).values(
                id=evaluation_context,
                tenant_id=ids["tenant"],
                employee_id=ids["employee"],
                organization_id=ids["organization"],
                workspace_id=target,
                principal_id=principal,
                created_by=ids["owner"],
            )
        )
        await connection.execute(
            insert(EmployeeReleaseEvaluationBinding).values(
                tenant_id=ids["tenant"],
                release_id=release,
                employee_id=ids["employee"],
                context_id=evaluation_context,
            )
        )
        fixtures = await _dataset_source_metadata(connection, ids, connector_ref, environment_ref)
        dataset = EvaluationDatasetSnapshot(
            schema_version=2,
            dataset_id=dataset_id,
            tenant_id=ids["tenant"],
            organization_id=ids["organization"],
            workspace_id=ids["workspace"],
            version=1,
            preset_checksum=PRESET_CHECKSUM,
            fixtures=fixtures,
            request_manifest=synthetic_request_manifest(),
        )
        dataset_checksum = payload_checksum(dataset.model_dump(mode="json"))
        await connection.execute(
            insert(EvaluationDataset).values(
                id=dataset_id,
                tenant_id=ids["tenant"],
                organization_id=ids["organization"],
                workspace_id=ids["workspace"],
                owner_principal_id=ids["owner"],
                business_key=f"sandbox-native-{dataset_id.hex}",
                name="Native SQL Dataset",
                status="active",
                current_version=1,
            )
        )
        await connection.execute(
            insert(DatasetVersion).values(
                tenant_id=ids["tenant"],
                dataset_id=dataset_id,
                version=1,
                snapshot=dataset.model_dump(mode="json"),
                checksum=dataset_checksum,
                created_by=ids["owner"],
                created_at=now,
            )
        )
        for fixture in fixtures:
            await connection.execute(
                insert(DatasetFixture).values(
                    tenant_id=ids["tenant"],
                    dataset_id=dataset_id,
                    dataset_version=1,
                    fixture_key=fixture.fixture_key,
                    source_version=fixture.source_version,
                    source_registration_id=fixture.source_registration_id,
                    artifact_id=fixture.artifact.artifact_id,
                    artifact_version=fixture.artifact.artifact_version,
                    evidence_id=fixture.evidence_id,
                )
            )
        spec = next(c for c in evaluation_preset().cases if c.case_id == "file_verify-N04")
        approved = case_input_for_dataset(dataset, dataset_checksum, spec)
        goal = await _artifact_metadata(
            connection,
            ids,
            ids["workspace"],
            approved.content,
            approved.checksum,
            approved.media_type,
        )
        await connection.execute(
            insert(EvaluationCaseInput).values(
                tenant_id=ids["tenant"],
                dataset_id=dataset_id,
                dataset_version=1,
                case_id=spec.case_id,
                artifact_id=goal.artifact_id,
                artifact_version=1,
                checksum=goal.checksum,
                preset_checksum=PRESET_CHECKSUM,
                created_by=ids["owner"],
                created_at=now,
            )
        )
        originals = (goal, *(b.artifact for b in approved.source_bindings))
        corpus = {(f.fixture_key, f.version): f for f in evaluation_preset().fixtures}
        downloads = (
            ArtifactDownload(
                "SQL goal",
                approved.media_type,
                approved.checksum,
                len(approved.content),
                approved.content,
            ),
            *(
                ArtifactDownload(
                    "SQL source",
                    corpus[b.source.fixture_key, b.source.version].media_type,
                    b.source.checksum,
                    corpus[b.source.fixture_key, b.source.version].byte_length,
                    corpus[b.source.fixture_key, b.source.version].content_utf8.encode(),
                )
                for b in approved.source_bindings
            ),
        )
        copies = tuple(
            [
                SandboxInputCopy(
                    original=original,
                    isolated=await _artifact_metadata(
                        connection, ids, target, data.content, data.checksum, data.media_type
                    ),
                )
                for original, data in zip(originals, downloads, strict=True)
            ]
        )
        await connection.execute(
            insert(ModelBudgetPool).values(
                profile_key="m3-acceptance-v1", tenant_id=ids["tenant"], created_by=ids["owner"]
            )
        )
    # At this point all twenty Dataset sources have passed native deferred constraints.
    candidate = AssemblyCandidateView(
        release_id=release,
        snapshot=AssembledReleaseSnapshot.model_validate(body),
        checksum=payload_checksum(body),
        evaluation_context_id=evaluation_context,
        evaluation_principal_id=principal,
        evaluation_workspace_id=target,
    )
    source = SandboxTaskSource(
        candidate,
        EvaluationDatasetVersionView(
            dataset=EvaluationDatasetView(
                id=dataset_id,
                tenant_id=ids["tenant"],
                organization_id=ids["organization"],
                workspace_id=ids["workspace"],
                owner_principal_id=ids["owner"],
                business_key=f"sandbox-native-{dataset_id.hex}",
                name="Native SQL Dataset",
                current_version=1,
                status="active",
            ),
            snapshot=dataset,
            checksum=dataset_checksum,
            created_by=ids["owner"],
            created_at=now,
        ),
        originals,
        downloads,
        spec.goal,
        False,
    )
    request = CreateSandboxTaskRequest(
        candidate_checksum=candidate.checksum,
        dataset=SandboxDatasetPin(dataset_id=dataset_id, version=1, checksum=dataset_checksum),
        case_id=spec.case_id,
        budget_round_key="native-sql",
        reason="Complete native SQL sandbox Task source graph",
    )
    subject = ctx.actors["admin"]
    authority = SandboxTaskAuthorization(
        ActorContext(
            subject.principal_id,
            ActorType.HUMAN,
            AuthenticationMethod.TRUSTED_SYSTEM,
            ids["tenant"],
            uuid4(),
            correlation_id="sandbox-native-sql",
            trace_id="a" * 32,
        ),
        ModelPolicyDefinition(name="Native SQL budget policy"),
    )

    async def verify() -> tuple[SandboxTaskSource, SandboxTaskAuthorization]:
        return source, authority

    store = SqlSandboxTasks(
        async_sessionmaker(ctx.engine, expire_on_commit=False), ctx.app.state.runtime.authorization
    )
    task_id = sandbox_task_identity(ids["tenant"], subject.principal_id, "native-sql-one")
    record = await store.create(
        subject, task_id, request, source, copies, authority, "native-sql-one", verify
    )
    async with ctx.engine.connect() as connection:
        assert (
            await connection.scalar(
                text("SELECT input_manifest->>'purpose' FROM tasks WHERE id=:id"), {"id": record.id}
            )
            == "sandbox"
        )
        for table, key in (
            ("sandbox_task_bindings", "task_id"),
            ("model_budget_task_bindings", "task_id"),
            ("temporal_dispatch_records", "target_id"),
        ):
            assert (
                await connection.scalar(
                    text(f"SELECT count(*) FROM {table} WHERE {key}=:id"),  # noqa: S608 -- fixed allowlist
                    {"id": record.id},
                )
                == 1
            )
        assert (
            await connection.scalar(
                text("SELECT count(*) FROM evaluation_case_tasks WHERE task_id=:id"),
                {"id": record.id},
            )
            == 0
        )


async def test_sandbox_table_is_an_immutable_source_with_existing_domain_foreign_keys(
    context: Context,
) -> None:
    async with context.engine.connect() as connection:
        columns = (
            (
                await connection.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema='public' AND table_name='sandbox_task_bindings'"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert {
            "tenant_id",
            "task_id",
            "release_id",
            "context_id",
            "dataset_id",
            "document",
            "checksum",
        } <= set(columns)
        assert "state" not in columns and "status" not in columns
        foreign_keys = (
            (
                await connection.execute(
                    text(
                        "SELECT conname FROM pg_constraint "
                        "WHERE conrelid='sandbox_task_bindings'::regclass AND contype='f'"
                    )
                )
            )
            .scalars()
            .all()
        )
        assert set(foreign_keys) == {
            "fk_sandbox_task",
            "fk_sandbox_candidate",
            "fk_sandbox_context",
            "fk_sandbox_dataset",
            "fk_sandbox_round",
        }
        immutable = await connection.scalar(
            text(
                "SELECT count(*) FROM pg_trigger WHERE tgrelid='sandbox_task_bindings'::regclass "
                "AND NOT tgisinternal AND tgname='sandbox_task_binding_immutable'"
            )
        )
        assert immutable == 1


async def test_sandbox_atomic_source_checks_are_deferred_on_both_task_and_binding(
    context: Context,
) -> None:
    async with context.engine.connect() as connection:
        rows = (
            await connection.execute(
                text(
                    "SELECT tgname,tgdeferrable,tginitdeferred FROM pg_trigger "
                    "WHERE tgname IN ('sandbox_task_source','sandbox_task_requires_source') "
                    "ORDER BY tgname"
                )
            )
        ).all()
        assert len(rows) == 2 and all(r.tgdeferrable and r.tginitdeferred for r in rows)
        body = await connection.scalar(
            text("SELECT pg_get_functiondef('gridcrew_sandbox_task_graph()'::regprocedure)")
        )
        assert "evaluation_case_tasks" in body and "sandbox_binding_checksum" in body
        assert "counts_toward_evaluation" in body and "model_budget_task_bindings" in body


async def test_forged_sandbox_task_without_atomic_source_facts_is_rejected(
    context: Context,
) -> None:
    identity = uuid4()
    ids = context.ids
    manifest = {
        "schema_version": 2,
        "purpose": "sandbox",
        "employee_id": str(ids["employee"]),
        "execution_principal_id": str(ids["owner"]),
        "evaluation_context_id": str(uuid4()),
        "goal_input": {
            "artifact_id": str(ids["artifact"]),
            "artifact_version": 1,
            "checksum": "a" * 64,
        },
        "sources": [],
        "require_approval": False,
    }
    async with context.engine.connect() as connection, connection.begin():
        with pytest.raises(
            DBAPIError, match="sandbox Task requires its original immutable binding"
        ):
            async with connection.begin_nested():
                await connection.execute(
                    text(
                        "INSERT INTO tasks (id,tenant_id,business_key,organization_id,workspace_id,"
                        "requester_principal_id,owner_principal_id,employee_release_id,goal,risk_level,"
                        "input_manifest,input_digest) "
                        "VALUES (:id,:tenant,:key,:organization,:workspace,"
                        ":owner,:owner,:release,'unqualified sandbox','low',"
                        "CAST(:manifest AS jsonb),:digest)"
                    ),
                    {
                        **ids,
                        "id": identity,
                        "key": f"sandbox-negative-{identity.hex}",
                        "manifest": json.dumps(manifest),
                        "digest": "b" * 64,
                    },
                )
                await connection.execute(text("SET CONSTRAINTS ALL IMMEDIATE"))
        assert (
            await connection.scalar(
                text("SELECT count(*) FROM tasks WHERE id=:id"), {"id": identity}
            )
            == 0
        )
