"""Typed synthetic metadata rows for Task query tests; no model or execution evidence."""

from types import SimpleNamespace
from typing import Any
from uuid import uuid4


class TaskDeliverableRows:
    def __init__(self) -> None:
        self.task = SimpleNamespace(
            id=uuid4(), tenant_id=uuid4(), organization_id=uuid4(), workspace_id=uuid4()
        )
        self.output, self.proof_id, self.op_id, self.link_id = (uuid4() for _ in range(4))
        t = self.task
        self.delivery: dict[str, Any] = dict(
            tenant_id=t.tenant_id,
            task_id=t.id,
            artifact_id=self.output,
            artifact_version=1,
            relation_type="agent_result",
        )
        self.version: dict[str, Any] = dict(
            tenant_id=t.tenant_id, artifact_id=self.output, version=1, checksum="a" * 64
        )
        self.link: dict[str, Any] = dict(
            id=self.link_id,
            tenant_id=t.tenant_id,
            artifact_id=self.output,
            artifact_version=1,
            evidence_id=self.proof_id,
            relation_type="supports",
            status="active",
        )
        self.evidence: dict[str, Any] = dict(
            id=self.proof_id,
            tenant_id=t.tenant_id,
            organization_id=t.organization_id,
            workspace_id=t.workspace_id,
            source_kind="task_agent_delivery_v1",
            source="gridcrew.task.agent.delivery.v1",
            verification_status="verified",
            verification_details={
                "profile": "gridcrew.task.agent.delivery.v1",
                "task_id": str(t.id),
                "output": {
                    "artifact_id": str(self.output),
                    "artifact_version": 1,
                    "checksum": "a" * 64,
                },
            },
        )
        self.operation: dict[str, Any] = dict(
            tenant_id=t.tenant_id,
            operation_id=self.op_id,
            task_id=t.id,
            operation_type="agent_delivery",
            target_type="task",
            target_id=t.id,
            state="applied",
            external_receipt={
                "task_id": str(t.id),
                "evidence_id": str(self.proof_id),
                "output_artifact_id": str(self.output),
                "output_artifact_version": 1,
                "output_checksum": "a" * 64,
            },
        )
