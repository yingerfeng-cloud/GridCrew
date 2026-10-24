"""Actual publication limits; origin, collector and assembler boundaries are doubles."""

from datetime import UTC, datetime
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4, uuid5

import pytest
from gridcrew_application import (
    ArtifactService,
    AuthenticationMethod,
    AuthorizationService,
    AuthorizationSubject,
    InvalidMutation,
)
from gridcrew_application.capability_identity import (
    capability_operation_id,
    capability_request_hash,
    nested_tool_operation_id,
    nested_tool_request_hash,
)
from gridcrew_contracts.assembly import FrozenContract, PayloadReference
from gridcrew_contracts.task_agent import (
    TaskAgentDeliveryRequest,
    TaskAgentNativeAttempt,
    TaskAgentNestedToolRequest,
    TaskAgentReceipt,
    task_step_request_checksum,
)
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_outputs import SqlTaskCapabilityOutputs
from gridcrew_persistence.capability_publication import (
    CapabilityResultOrigin,
    SqlCapabilityResultPublication,
)
from gridcrew_persistence.task_agent_delivery import SqlTaskAgentDeliveryReader
from gridcrew_persistence.task_agent_delivery_publication import SqlTaskAgentDeliveryPublisher
from gridcrew_persistence.task_delivery_authorizations import SqlTaskDeliveryAuthorizations
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_approved_execution import approved_step


class Output(FrozenContract):
    text: str


@pytest.mark.parametrize("stage", ["capability", "nested_tool", "delivery"])
async def test_approval_output_cap_is_rechecked_before_artifact_creation_or_upload(
    monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    f, source, parent, native = await approved_step(monkeypatch, limit=1)
    await source.read(parent)
    collector = AuthorizationSubject(
        uuid4(),
        ActorType.SERVICE,
        AuthenticationMethod.TRUSTED_SYSTEM,
        f.task.tenant_id,
        "synthetic",
        "synthetic",
        "a" * 32,
    )
    artifacts = SimpleNamespace(create_artifact=AsyncMock(), upload_version=AsyncMock())
    sessions = cast(async_sessionmaker[AsyncSession], f)
    authorization = cast(AuthorizationService, f.control_authorization)
    if stage == "delivery":
        reader = SqlTaskAgentDeliveryReader(sessions, f.producer, native)
        outputs = SimpleNamespace(_delivery=reader)
        authorization_writer = Mock(spec=SqlTaskDeliveryAuthorizations)
        publisher = SqlTaskAgentDeliveryPublisher(
            sessions,
            reader,
            cast(SqlTaskCapabilityOutputs, outputs),
            authorization,
            collector,
            cast(ArtifactService, artifacts),
            authorizations=cast(SqlTaskDeliveryAuthorizations, authorization_writer),
        )
        publisher._assembler = SimpleNamespace(  # type: ignore[assignment]
            prepare=AsyncMock(return_value=SimpleNamespace(content=b"xx"))
        )
        monkeypatch.setattr(publisher, "_collector_context", AsyncMock(return_value=(None, f.task)))
        monkeypatch.setattr(
            publisher,
            "_primary",
            AsyncMock(return_value=(parent.decision.inputs.input_references[0], 1)),
        )
        monkeypatch.setattr(publisher, "_operation", AsyncMock(return_value=None))
        request = TaskAgentDeliveryRequest(
            decision=parent.decision,
            plan=await f.plan_reader.read(parent.decision),
            approval=parent.approval,
            receipts=(
                TaskAgentReceipt(
                    execution_id=uuid4(),
                    step_key=parent.step.step_key,
                    capability=parent.step.capability,
                    output=PayloadReference(
                        artifact_id=uuid4(), artifact_version=1, checksum="e" * 64
                    ),
                    evidence_id=uuid4(),
                    evidence_checksum="f" * 64,
                    tool_operations=parent.step.tool_operations,
                ),
            ),
        )
        with pytest.raises(InvalidMutation, match="approval condition"):
            await publisher.deliver(request)
        assert authorization_writer.mock_calls == []
    else:
        request_step = (
            TaskAgentNestedToolRequest(parent=parent, tool=f.d.tool)
            if stage == "nested_tool"
            else parent
        )
        publisher_base = SqlCapabilityResultPublication(
            sessions,
            authorization,
            collector,
            cast(ArtifactService, artifacts),
            publication_key="synthetic",
            output_title="Synthetic",
            output_filename="synthetic.json",
        )
        monkeypatch.setattr(
            publisher_base, "_collector_context", AsyncMock(return_value=(None, f.task))
        )
        operation, digest, capability = (
            (
                nested_tool_operation_id(request_step),
                nested_tool_request_hash(request_step),
                request_step.tool,
            )
            if isinstance(request_step, TaskAgentNestedToolRequest)
            else (
                capability_operation_id(parent),
                capability_request_hash(parent),
                parent.step.capability,
            )
        )
        attempt = TaskAgentNativeAttempt(
            binding=f.frame.parent,
            activity_id="synthetic-activity",
            attempt=1,
            request_checksum=task_step_request_checksum(parent),
        )
        registration = uuid5(operation, "registration")
        origin = CapabilityResultOrigin(
            kind="tool_call" if stage == "nested_tool" else "skill_run",
            registration_id=registration,
            attempt_id=uuid5(registration, payload_checksum(attempt.model_dump(mode="json"))),
            task_id=f.task.id,
            capability=capability,
            request_checksum=digest,
            parameter_checksum="a" * 64,
            implementation_digest="b" * 64,
            output_schema_checksum="c" * 64,
            native_attempt=attempt,
            actor_principal_id=parent.decision.inputs.context.actor_principal_id,
            recorded_at=datetime.now(UTC),
            output=Output(text="synthetic nonsensitive"),
        )
        with pytest.raises(InvalidMutation, match="approval condition"):
            await publisher_base._publish(request_step, AsyncMock(return_value=origin))
    artifacts.create_artifact.assert_not_awaited()
    artifacts.upload_version.assert_not_awaited()
