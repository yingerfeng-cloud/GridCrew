"""Actual publication/control services; SQL, native, projection and blob are explicit doubles."""

from dataclasses import dataclass, replace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application.execution import BUILTIN_TASK_WORKFLOW
from gridcrew_contracts import InspectTaskArtifactResult, TaskWorkflowInput
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_persistence.models import (
    Artifact,
    ArtifactVersion,
    DigitalEmployee,
    TenantMembership,
    WorkflowExecutionChain,
    WorkflowExecutionRun,
)
from gridcrew_persistence.task_agent_controls import SqlTaskAgentControlStore
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_assembly_snapshot import snapshot as assembled_snapshot
from tests.fixtures.m3_delivery import DeliveryFixture
from tests.fixtures.m3_task_delivery_publication import publication_fixture


@dataclass
class ControlFixture:
    delivery: DeliveryFixture
    store: SqlTaskAgentControlStore
    request: TaskWorkflowInput
    events: list[dict[str, Any]]
    result: InspectTaskArtifactResult | None

    @property
    def identity(self) -> dict[str, str]:
        return {"namespace": "software", "workflow_id": "software", "run_id": "software"}


async def control_fixture(
    monkeypatch: pytest.MonkeyPatch, *, publish: bool = True
) -> ControlFixture:
    from tests.fixtures import m3_model_messages

    original_snapshot = assembled_snapshot

    def qualified_snapshot() -> dict[str, Any]:
        value = original_snapshot()
        value["workflow"]["type"] = BUILTIN_TASK_WORKFLOW
        return value

    monkeypatch.setattr(m3_model_messages, "snapshot", qualified_snapshot)
    d, publisher = await publication_fixture(monkeypatch)
    sql, inner = d.f.f.f, d.f.f.f.f
    c = d.request.decision.inputs.context
    snapshot = AssembledReleaseSnapshot.model_validate(inner.release.snapshot)
    inner.release.digital_employee_id = snapshot.employee_id
    inner.task.input_manifest = TaskAgentInputManifest(
        purpose=c.purpose,
        employee_id=snapshot.employee_id,
        execution_principal_id=c.actor_principal_id,
        evaluation_context_id=uuid4(),
        goal_input=d.request.decision.inputs.input_references[0],
        sources=d.request.decision.inputs.input_references[1:],
    ).model_dump(mode="json")
    inner.task.input_digest, inner.task.owner_principal_id = c.input_digest, c.actor_principal_id
    inner.chain.workflow_type = snapshot.workflow.type
    inner.chain.worker_build_id = inner.run.worker_build_id = snapshot.workflow.build_id
    sql.rows[DigitalEmployee] = [
        DigitalEmployee(
            id=snapshot.employee_id,
            tenant_id=c.scope.tenant_id,
            principal_id=c.actor_principal_id,
            status="active",
        )
    ]
    sql.rows[TenantMembership] = [
        TenantMembership(
            id=inner.original_actor.membership_id,
            tenant_id=c.scope.tenant_id,
            principal_id=c.actor_principal_id,
            status="active",
        )
    ]
    sql.rows[WorkflowExecutionChain], sql.rows[WorkflowExecutionRun] = [inner.chain], [inner.run]
    result = await publisher.deliver(d.request) if publish else None
    if result is not None:
        # Mirror the actual successful M1 upload into the explicit SQL adapter.
        # No output, protected Evidence or receipt is seeded independently.
        a = d.f.store.artifacts[result.output_artifact_id]
        v = d.f.store.versions[result.output_artifact_id, result.output_artifact_version]
        row = Artifact(
            id=a.id,
            tenant_id=a.tenant_id,
            workspace_id=a.workspace_id,
            business_key=a.business_key,
            status=a.status,
            version=a.version,
            current_version=a.current_version,
            created_by=v.created_by,
            updated_by=v.created_by,
        )
        sql.rows[Artifact] = [row]
        sql.rows[ArtifactVersion].append(
            ArtifactVersion(
                tenant_id=a.tenant_id,
                artifact_id=a.id,
                version=v.version,
                checksum=v.checksum,
                size_bytes=v.size_bytes,
                media_type=v.media_type,
                storage_status=v.storage_status,
                scan_status=v.scan_status,
                created_by=v.created_by,
            )
        )
        original_get = d.f.store.get_artifact

        async def get_artifact(tenant_id: Any, artifact_id: Any) -> Any:
            value = await original_get(tenant_id, artifact_id)
            current = next((r for r in sql.rows[Artifact] if r.id == artifact_id), None)
            return (
                replace(value, status=current.status, version=current.version)
                if (value is not None and current is not None)
                else value
            )

        monkeypatch.setattr(d.f.store, "get_artifact", get_artifact)
    events: list[dict[str, Any]] = []

    async def project(_: object, **kwargs: Any) -> None:
        if not any(e["source_event_id"] == kwargs["source_event_id"] for e in events):
            events.append(kwargs)

    monkeypatch.setattr("gridcrew_persistence.task_agent_controls._append_execution_event", project)
    return ControlFixture(
        d,
        SqlTaskAgentControlStore(
            cast(async_sessionmaker[AsyncSession], sql),
            inner.authorization,
            d.f.artifacts,
        ),
        TaskWorkflowInput(
            tenant_id=c.scope.tenant_id,
            task_id=c.owner_id,
            correlation_id="synthetic-control",
            trace_id="synthetic-control",
            projection_sequence=4,
        ),
        events,
        result,
    )
