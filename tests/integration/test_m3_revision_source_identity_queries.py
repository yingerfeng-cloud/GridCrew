"""Real PG accepted-addition statements, not a human/model or complete 180-Run proof.

Only the independently tested initial approved_evaluation_request port is isolated.
AsyncSession, Task/accepted-row/link/Artifact/Evidence/source queries and attach
conditions execute unchanged against PostgreSQL. Legacy environment metadata is
enough for the source-registration statement guard; no endpoint, S3, connector
execution, human permission, model call or full deferred initial Run is claimed.
Every inserted row is rolled back without relaxing or disabling a DB guard.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_catalog import evaluation_preset
from gridcrew_application.evaluation_request_inputs import (
    bind_case_request,
    synthetic_request_manifest,
)
from gridcrew_application.model_call_identity import model_request_hash
from gridcrew_application.model_input_exports import ApprovedModelPayload, case_input_payload_v2
from gridcrew_application.task_input_revisions import (
    TaskModelInputRevision,
    TaskModelInputRevisions,
    task_agent_revision_digest,
)
from gridcrew_contracts.assembly import AssetScopeContract, AssetVersionContract, PayloadReference
from gridcrew_contracts.document_connector import DocumentReadInput
from gridcrew_contracts.evaluation_requests import (
    EvaluationRequestBinding,
    EvaluationRequestSourceBinding,
)
from gridcrew_contracts.gateways import ModelCallInputs
from gridcrew_contracts.source_reads import SourceReadView
from gridcrew_contracts.task_agent_input_values import TaskAgentInputRequestSchema
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence import evaluation_request_inputs as module
from gridcrew_persistence.models import (
    ArtifactEvidenceLink,
    EmployeeRelease,
    Evidence,
    InputRequest,
    InputRevision,
    InputRevisionArtifact,
    Task,
)
from gridcrew_persistence.registry_models import (
    Connector,
    ConnectorEnvironment,
    ConnectorEnvironmentBinding,
    ConnectorVersion,
)
from gridcrew_persistence.source_read_models import ConnectorSourceRead, ConnectorSourceRegistration
from sqlalchemy.ext.asyncio import AsyncSession

from tests.fixtures.m3_task_input_revisions import InputRevisionFixture
from tests.integration.test_m3_explicit_case_request_constraints import artifact_metadata
from tests.integration.test_m3_registry_api import Context
from tests.integration.test_m3_registry_api import context as context

pytestmark = pytest.mark.integration


def scoped_descriptor(
    original: TaskAgentInputRequestSchema,
    scope: AssetScopeContract,
    task_id: UUID,
    release: AssetVersionContract,
    baseline: str,
) -> TaskAgentInputRequestSchema:
    """Validate every nested reference before the native fixture inserts accepted rows."""
    return TaskAgentInputRequestSchema.model_validate(
        {
            **original.model_dump(mode="json"),
            "scope": scope.model_dump(mode="json"),
            "task_id": str(task_id),
            "release": release.model_dump(mode="json"),
            "baseline_input_digest": baseline,
            "requirements": [
                {
                    **requirement.model_dump(mode="json"),
                    "capability": {
                        **requirement.capability.model_dump(mode="json"),
                        "scope": scope.model_dump(mode="json"),
                    },
                }
                for requirement in original.requirements
            ],
        }
    )


@asynccontextmanager
async def stored_addition(
    ctx: Context, monkeypatch: pytest.MonkeyPatch, damage: str = "none"
) -> AsyncIterator[
    tuple[AsyncSession, ModelCallInputs, ApprovedModelPayload, TaskModelInputRevisions]
]:
    """Use real metadata/FKs, with the initial Dataset/Run authorization port explicit."""
    accepted = await InputRevisionFixture().initialize("artifact")
    now, identity = datetime.now(UTC), uuid4()
    scope = AssetScopeContract(
        tenant_id=ctx.ids["tenant"],
        organization_id=ctx.ids["organization"],
        workspace_id=ctx.ids["workspace"],
    )
    case = next(case for case in evaluation_preset().cases if case.case_id == "file_verify-N04")
    fixture = next(
        f for f in evaluation_preset().fixtures if (f.fixture_key, f.version) == ("file.records", 1)
    )
    initial_fixture = next(
        f for f in evaluation_preset().fixtures if f.reference() == case.input_fixture_references[0]
    )
    async with ctx.engine.connect() as connection:
        transaction = await connection.begin()
        try:
            initial_id, _, _ = await artifact_metadata(
                connection,
                ctx,
                {
                    "checksum": initial_fixture.checksum,
                    "size_bytes": initial_fixture.byte_length,
                },
            )
            initial_ref = PayloadReference(
                artifact_id=initial_id, artifact_version=1, checksum=initial_fixture.checksum
            )
            manifest = synthetic_request_manifest()
            approved = case_input_payload_v2(
                case,
                bound_request=bind_case_request(
                    manifest,
                    EvaluationRequestBinding(
                        dataset_id=uuid4(),
                        dataset_version=1,
                        dataset_checksum="a" * 64,
                        case_id=case.case_id,
                        request_manifest_checksum=payload_checksum(
                            manifest.model_dump(mode="json")
                        ),
                    ),
                ),
                source_bindings=(
                    EvaluationRequestSourceBinding(
                        source=initial_fixture.reference(), artifact=initial_ref
                    ),
                ),
            )
            goal_id, _, _ = await artifact_metadata(
                connection,
                ctx,
                {
                    "checksum": approved.checksum,
                    "size_bytes": len(approved.content),
                },
            )
            extra_id, _, _ = await artifact_metadata(
                connection,
                ctx,
                {
                    "checksum": fixture.checksum,
                    "size_bytes": fixture.byte_length,
                },
                damage="workspace" if damage == "Artifact_scope" else None,
            )
            goal = PayloadReference(
                artifact_id=goal_id, artifact_version=1, checksum=approved.checksum
            )
            extra = PayloadReference(
                artifact_id=extra_id, artifact_version=1, checksum=fixture.checksum
            )
            task_manifest = {
                "schema_version": 2,
                "purpose": "evaluation",
                "employee_id": str(ctx.ids["employee"]),
                "execution_principal_id": str(ctx.ids["owner"]),
                "evaluation_context_id": str(uuid4()),
                "goal_input": goal.model_dump(mode="json"),
                "sources": [initial_ref.model_dump(mode="json")],
                "require_approval": False,
            }
            baseline = payload_checksum(task_manifest)
            async with AsyncSession(bind=connection, expire_on_commit=False) as session:
                release = await session.get(EmployeeRelease, ctx.ids["release"])
                assert release is not None
                release_ref = AssetVersionContract(
                    kind="employee_release",
                    scope=scope,
                    object_id=release.id,
                    version=release.release_version,
                    checksum=release.checksum,
                )
                task = Task(
                    id=identity,
                    tenant_id=ctx.ids["tenant"],
                    business_key="revision-sql-" + identity.hex,
                    organization_id=ctx.ids["organization"],
                    workspace_id=ctx.ids["workspace"],
                    requester_principal_id=ctx.ids["owner"],
                    owner_principal_id=ctx.ids["owner"],
                    employee_release_id=release.id,
                    goal=case.goal,
                    risk_level="low",
                    input_manifest=task_manifest,
                    input_digest=baseline,
                )
                session.add(task)
                await session.flush()
                schema = scoped_descriptor(accepted.schema, scope, identity, release_ref, baseline)
                values = accepted.values(artifact=extra.model_dump(mode="json"))
                digest = task_agent_revision_digest(identity, 1, schema, values)
                inputs = ModelCallInputs.model_validate(
                    {
                        **accepted.inputs.model_dump(mode="json"),
                        "policy": {
                            **accepted.inputs.policy.model_dump(mode="json"),
                            "scope": scope.model_dump(mode="json"),
                        },
                        "input_references": (goal, initial_ref, extra),
                        "context": {
                            **accepted.inputs.context.model_dump(mode="json"),
                            "scope": scope,
                            "owner_id": identity,
                            "release": release_ref,
                            "actor_principal_id": ctx.ids["owner"],
                            "input_digest": digest,
                        },
                    }
                )
                opening = InputRequest(
                    id=uuid4(),
                    tenant_id=ctx.ids["tenant"],
                    task_id=identity,
                    round=1,
                    schema=schema.model_dump(mode="json"),
                    baseline_input_digest=baseline,
                    assignee_principal_id=ctx.ids["owner"],
                    close_reason="provided",
                    closed_at=now,
                    deadline_at=now + timedelta(seconds=30),
                )
                session.add(opening)
                await session.flush()
                revision = InputRevision(
                    id=uuid4(),
                    tenant_id=ctx.ids["tenant"],
                    task_id=identity,
                    request_id=opening.id,
                    round=1,
                    revision=1,
                    submitted_by=ctx.ids["owner"],
                    values=values.model_dump(mode="json"),
                    input_digest=digest,
                )
                session.add(revision)
                await session.flush()
                if damage != "missing_accepted_link":
                    linked = initial_ref if damage == "wrong_accepted_link" else extra
                    session.add(
                        InputRevisionArtifact(
                            tenant_id=ctx.ids["tenant"],
                            input_revision_id=revision.id,
                            artifact_id=linked.artifact_id,
                            artifact_version=linked.artifact_version,
                        )
                    )
                    await session.flush()
                # Fixed legacy metadata is sufficient for actual source/registration SQL guards.
                # This is deliberately not an executable ConnectorEnvironment certificate.
                source_scope = AssetScopeContract(tenant_id=ctx.ids["tenant"])
                connector_id, environment_id = uuid4(), uuid4()
                for cls, object_id in (
                    (Connector, connector_id),
                    (ConnectorEnvironment, environment_id),
                ):
                    session.add(
                        cls(
                            id=object_id,
                            tenant_id=ctx.ids["tenant"],
                            owner_principal_id=ctx.ids["owner"],
                            business_key="revision-source-" + object_id.hex,
                            name="PG metadata fixture",
                            created_by=ctx.ids["owner"],
                            updated_by=ctx.ids["owner"],
                            current_version=None,
                        )
                    )
                await session.flush()
                connector_snapshot = {
                    "kind": "connector",
                    "object_id": str(connector_id),
                    "version": 1,
                    "scope": source_scope.model_dump(mode="json"),
                    "definition": {
                        "binding_id": "gridcrew.m3.document.read.v1",
                        "implementation_digest": "b" * 64,
                        "input_schema": {"type": "object"},
                        "output_schema": {"type": "object"},
                        "dependencies": [],
                    },
                }
                connector_sha = payload_checksum(connector_snapshot)
                session.add(
                    ConnectorVersion(
                        tenant_id=ctx.ids["tenant"],
                        object_id=connector_id,
                        version=1,
                        snapshot=connector_snapshot,
                        checksum=connector_sha,
                        created_by=ctx.ids["owner"],
                    )
                )
                await session.flush()
                environment_snapshot = {
                    "kind": "connector_environment",
                    "object_id": str(environment_id),
                    "version": 1,
                    "scope": source_scope.model_dump(mode="json"),
                    "definition": {"kind": "legacy_metadata_statement_fixture"},
                }
                environment_sha = payload_checksum(environment_snapshot)
                session.add(
                    ConnectorEnvironmentBinding(
                        tenant_id=ctx.ids["tenant"],
                        object_id=environment_id,
                        version=1,
                        snapshot=environment_snapshot,
                        checksum=environment_sha,
                        created_by=ctx.ids["owner"],
                        connector_id=connector_id,
                        connector_version=1,
                        endpoint_allowlist=["http://127.0.0.1:39311"],
                        endpoint_allowlist_checksum=payload_checksum(["http://127.0.0.1:39311"]),
                    )
                )
                await session.flush()
                source = SourceReadView(
                    id=uuid4(),
                    tenant_id=ctx.ids["tenant"],
                    actor_id=ctx.ids["owner"],
                    operation_key="revision-sql." + identity.hex,
                    connector=AssetVersionContract(
                        kind="connector",
                        scope=source_scope,
                        object_id=connector_id,
                        version=1,
                        checksum=connector_sha,
                    ),
                    environment=AssetVersionContract(
                        kind="connector_environment",
                        scope=source_scope,
                        object_id=environment_id,
                        version=1,
                        checksum=environment_sha,
                    ),
                    input=DocumentReadInput(
                        document_key="unapproved.fixture"
                        if damage == "wrong_source_key"
                        else fixture.fixture_key,
                        document_version=fixture.version,
                        expected_checksum=fixture.checksum,
                    ),
                    request_checksum="c" * 64,
                    response_checksum="d" * 64,
                    receipt_id=uuid4(),
                    service_version="gridcrew.synthetic-document-service.v1",
                    media_type=fixture.media_type,
                    size_bytes=fixture.byte_length,
                    data_time=now,
                    observed_at=now,
                )
                session.add(
                    ConnectorSourceRead(
                        id=source.id,
                        tenant_id=source.tenant_id,
                        actor_id=source.actor_id,
                        connector_id=connector_id,
                        connector_version=1,
                        environment_id=environment_id,
                        environment_version=1,
                        operation_key=source.operation_key,
                        request_checksum=source.request_checksum,
                        response_checksum=source.response_checksum,
                        observed_at=now,
                        snapshot=source.model_dump(mode="json"),
                    )
                )
                await session.flush()
                artifact_workspace = (
                    ctx.scopes[3] if damage == "Artifact_scope" else ctx.ids["workspace"]
                )
                artifact_org = (
                    ctx.scopes[0] if damage == "Artifact_scope" else ctx.ids["organization"]
                )
                evidence = Evidence(
                    id=uuid4(),
                    tenant_id=ctx.ids["tenant"],
                    organization_id=artifact_org,
                    workspace_id=artifact_workspace,
                    actor_id=ctx.ids["owner"],
                    source_kind="connector_diagnostic_read",
                    source="connector-source-read:" + str(source.id),
                    request_id=str(source.receipt_id),
                    service_or_model_version=source.service_version,
                    data_time=now,
                    checksum=fixture.checksum,
                    verification_status="verified",
                    verification_details={
                        "source_read_id": str(source.id),
                        "request_checksum": source.request_checksum,
                        "response_checksum": source.response_checksum,
                    },
                    schema_version=1,
                    correlation_id="native-metadata",
                    trace_id="a" * 32,
                )
                session.add(evidence)
                await session.flush()
                link = ArtifactEvidenceLink(
                    id=uuid4(),
                    tenant_id=ctx.ids["tenant"],
                    artifact_id=extra_id,
                    artifact_version=1,
                    evidence_id=evidence.id,
                    relation_type="source",
                    status="active",
                    created_by=ctx.ids["owner"],
                )
                session.add(link)
                await session.flush()
                session.add(
                    ConnectorSourceRegistration(
                        id=uuid4(),
                        tenant_id=ctx.ids["tenant"],
                        actor_id=ctx.ids["owner"],
                        source_read_id=source.id,
                        artifact_id=extra_id,
                        artifact_version=1,
                        checksum=fixture.checksum,
                        evidence_id=evidence.id,
                        link_id=link.id,
                        created_at=now,
                    )
                )
                await session.flush()
                facts = TaskModelInputRevisions(
                    model_request_hash(inputs),
                    payload_checksum(inputs.context.model_dump(mode="json")),
                    (
                        TaskModelInputRevision(
                            revision.id,
                            opening.id,
                            1,
                            digest,
                            schema,
                            values,
                            submitted_by=revision.submitted_by,
                        ),
                    ),
                    accepted_artifacts=(extra,),
                )

                async def initial_authority(
                    actual: AsyncSession,
                    tenant: UUID,
                    task_id: UUID,
                    reference: PayloadReference,
                    *,
                    historical: bool = False,
                ) -> ApprovedModelPayload:
                    assert actual is session and (tenant, task_id, reference) == (
                        ctx.ids["tenant"],
                        identity,
                        goal,
                    )
                    assert historical is False
                    return approved

                monkeypatch.setattr(module, "approved_evaluation_request", initial_authority)
                if damage == "wrong_Task":
                    inputs = inputs.model_copy(
                        update={"context": inputs.context.model_copy(update={"owner_id": uuid4()})}
                    )
                yield session, inputs, approved, facts
        finally:
            await transaction.rollback()


async def test_pg_accepted_addition_identity_attach_statements(
    context: Context, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with stored_addition(context, monkeypatch) as (session, request, initial, facts):
        mapped = await module.evaluation_revision_source_bindings(session, request, initial)
        assert len(mapped) == 1
        assert (mapped[0].source.fixture_key, mapped[0].source.version) == ("file.records", 1)
        assert mapped[0].artifact == request.input_references[-1]
        assert initial.revision_sources is None
        attached = await module.attach_evaluation_revision_sources(session, request, initial, facts)
        assert attached.source_bindings == initial.source_bindings
        assert attached.revision_sources is not None
        assert attached.revision_sources.source_bindings == mapped
        assert attached.revision_sources.revisions_checksum == payload_checksum(
            facts.payload(request)
        )


@pytest.mark.parametrize(
    "damage",
    [
        "missing_accepted_link",
        "wrong_accepted_link",
        "wrong_Task",
        "wrong_source_key",
        "Artifact_scope",
    ],
)
async def test_pg_addition_rejects_wrong_accepted_link_or_source_identity(
    context: Context, monkeypatch: pytest.MonkeyPatch, damage: str
) -> None:
    async with stored_addition(context, monkeypatch, damage) as (session, request, initial, facts):
        with pytest.raises(InvalidMutation):
            await module.evaluation_revision_source_bindings(session, request, initial)
        with pytest.raises(InvalidMutation):
            await module.attach_evaluation_revision_sources(session, request, initial, facts)
