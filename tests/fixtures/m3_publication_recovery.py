"""Actual original command/lifecycle/manual facts and cleanup; explicit SQL/IAM/blob ports."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    AuthenticationMethod,
    AuthorizationSubject,
    TaskCommandService,
    UpdateDispatch,
)
from gridcrew_application.tasks import TaskRecord, TaskStore
from gridcrew_contracts import TaskLifecycleCommandMessage, TaskWorkflowInput
from gridcrew_contracts.task_publication_recovery import TaskPublicationResolutionSelection
from gridcrew_domain import ActorType
from gridcrew_persistence.models import ExecutionProjection, TemporalDispatchRecord
from gridcrew_persistence.task_commands import SqlTaskCommandStore
from gridcrew_persistence.task_lifecycle import SqlTaskLifecycleStore
from gridcrew_persistence.task_publication_recovery import SqlTaskPublicationRecovery
from gridcrew_tool_gateway import document_publications as gateway_module
from gridcrew_tool_gateway.document_publications import PublicationOutcomeUnknown

from tests.fixtures.m3_publication_execution import PublicationExecutionFixture
from tests.fixtures.m3_publication_transport import ServiceTransportDouble


class PublicationRecoveryFixture:
    def __init__(self, f: PublicationExecutionFixture, monkeypatch: pytest.MonkeyPatch) -> None:
        self.f = f
        self.controls = f.controls(monkeypatch)
        self.recovery = SqlTaskPublicationRecovery(f.sessions, f.p.authorization)
        self.lifecycle = SqlTaskLifecycleStore(f.sessions, f.p.authorization)
        assert f.base.manifest.approver_principal_id is not None
        self.operator = AuthorizationSubject(
            f.base.manifest.approver_principal_id,
            ActorType.HUMAN,
            AuthenticationMethod.TRUSTED_SYSTEM,
            f.base.task.tenant_id,
            "synthetic-recovery",
            "synthetic-recovery",
            "a" * 32,
        )

        async def task(tenant: UUID, identity: UUID) -> TaskRecord | None:
            if (tenant, identity) != (f.base.task.tenant_id, f.base.task.id):
                return None
            # Actual Task metadata projected through an explicit TaskStore SQL port.
            return cast(
                TaskRecord,
                SimpleNamespace(
                    id=identity,
                    tenant_id=tenant,
                    organization_id=f.base.task.organization_id,
                    workspace_id=f.base.task.workspace_id,
                    version=f.base.task.version,
                    owner_principal_id=f.base.task.owner_principal_id,
                    execution=SimpleNamespace(state="compensation_pending"),
                ),
            )

        self.commands = TaskCommandService(
            f.p.authorization,
            cast(TaskStore, SimpleNamespace(get_task=task)),
            SqlTaskCommandStore(f.sessions),
            publication_recovery=self.recovery,
        )

    @property
    def identity(self) -> dict[str, str]:
        return {
            "namespace": self.f.base.chain.namespace,
            "workflow_id": self.f.base.chain.workflow_id,
            "run_id": self.f.base.chain.current_run_id,
        }

    def projection(self, sequence: int = 5) -> None:
        self.projection_version = sequence
        f = self.f
        now = datetime.now(UTC)
        f.database.rows[ExecutionProjection] = [
            ExecutionProjection(
                tenant_id=f.base.task.tenant_id,
                task_id=f.base.task.id,
                state="compensation_pending",
                detail_code="compensation_activity_failed",
                namespace=f.base.chain.namespace,
                workflow_id=f.base.chain.workflow_id,
                run_id=f.base.chain.current_run_id,
                run_generation=f.base.chain.current_generation,
                run_sequence=sequence,
                chain_sequence=sequence,
                progress=95,
                source="workflow_activity",
                source_event_id="synthetic-projection",
                observed_at=now,
                synchronized_at=now,
                sync_status="current",
            )
        ]

    async def command(self, *, disposition: str | None = None) -> TaskLifecycleCommandMessage:
        view = await self.commands.get_publication_recovery(self.operator, self.f.base.task.id)
        selection = TaskPublicationResolutionSelection.model_validate(
            {
                "registration_id": str(view.registration_id),
                "frame_checksum": view.frame_checksum,
                "disposition": disposition
                or (
                    "retain_recorded_effect"
                    if view.effect == "recorded"
                    else "accept_unknown_effect"
                ),
            }
        )
        command_id = uuid4()
        await self.commands.resume_compensation(
            self.operator,
            task_id=self.f.base.task.id,
            command_id=command_id,
            expected_projection_version=self.projection_version,
            reason="Handle retained external effect without reversal or another send",
            publication_resolution=selection,
        )
        return TaskLifecycleCommandMessage(
            tenant_id=self.f.base.task.tenant_id,
            task_id=self.f.base.task.id,
            command_id=command_id,
            command_type="resume_compensation",
        )

    def cleanup_request(self) -> TaskWorkflowInput:
        return TaskWorkflowInput(
            tenant_id=self.f.base.task.tenant_id,
            task_id=self.f.base.task.id,
            correlation_id="synthetic-cleanup",
            trace_id="a" * 32,
            projection_sequence=7,
        )

    def dispatch(self, message: TaskLifecycleCommandMessage) -> UpdateDispatch:
        row = next(
            d
            for d in self.f.database.rows[TemporalDispatchRecord]
            if d.command_id == message.command_id
        )
        return UpdateDispatch(
            row.id,
            row.tenant_id,
            message.task_id,
            message.command_id,
            "resume_compensation",
            self.identity["workflow_id"],
            row.payload,
            row.payload_hash,
            row.attempt_count,
            row.expires_at,
        )


async def recovery_fixture(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, unknown: bool = False
) -> tuple[PublicationRecoveryFixture, ServiceTransportDouble]:
    f = await PublicationExecutionFixture.create(monkeypatch)
    transport = ServiceTransportDouble(tmp_path / "manual-recovery-service")
    monkeypatch.setattr(gateway_module, "_http", transport)
    await f.p.executor.execute(f.p.request)
    await f.approved()
    if unknown:
        transport.fail_after_write = True
        with pytest.raises(PublicationOutcomeUnknown):
            await f.executor.execute(f.request)
    else:
        await f.executor.execute(f.request)
    f.mirror_m1()
    result = PublicationRecoveryFixture(f, monkeypatch)
    result.projection()
    return result, transport
