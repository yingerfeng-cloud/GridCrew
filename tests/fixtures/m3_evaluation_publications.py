"""Real publication store/Gateway algorithms; SQL/native/predecessor/transport are doubles."""

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import cast
from uuid import UUID

import pytest
from gridcrew_contracts.evaluation_capabilities import HistoricalCapabilityRegistration
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeActivity,
    NativePublicationPreviewFact,
    NativeStepFact,
)
from gridcrew_contracts.task_publication_dispatches import (
    PUBLICATION_OPERATION,
    PUBLICATION_SEND_OPERATION,
)
from gridcrew_contracts.task_publication_previews import (
    PREVIEW_OPERATION,
    TaskPublicationPreviewDispatch,
    TaskPublicationPreviewRequest,
)
from gridcrew_persistence.capability_models import ToolCall
from gridcrew_persistence.evaluation_capability_sources import _Rows
from gridcrew_persistence.task_publication_dispatches import BoundPublicationWriteAuthority
from gridcrew_tool_gateway import document_publications as gateway_module
from gridcrew_tool_gateway.document_publications import (
    DocumentPublicationGateway,
    PublicationOutcomeUnknown,
)

from tests.fixtures.m3_evaluation_models import EvaluationModelFixture
from tests.fixtures.m3_model_call_inputs import inputs as base_inputs
from tests.fixtures.m3_publication_transport import ServiceTransportDouble
from tests.fixtures.m3_publication_writes import PublicationWriteFixture


async def publication_inventory(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state: str = "success"
) -> tuple[
    PublicationWriteFixture,
    _Rows,
    EvaluationCaseNativeSources,
    dict[UUID, HistoricalCapabilityRegistration],
    ServiceTransportDouble,
]:
    def inputs():  # type: ignore[no-untyped-def]
        value = base_inputs()
        return value.model_copy(
            update={"context": value.context.model_copy(update={"purpose": "evaluation"})}
        )

    monkeypatch.setattr("tests.fixtures.m3_model_messages.inputs", inputs)
    f = await PublicationWriteFixture.create(monkeypatch)
    transport = ServiceTransportDouble(tmp_path / "service-algorithm")
    monkeypatch.setattr(gateway_module, "_http", transport)
    preview_ref = await f.p.executor.execute(f.p.request)
    await f.approve()
    checked = await f.store.prepare(f.request)
    authority = BoundPublicationWriteAuthority(f.store, f.request)
    gateway = DocumentPublicationGateway(authority, f.p.artifacts, f.p.credentials)
    if state != "prepared":
        transport.fail_after_write = state == "unknown"
        try:
            await gateway.publish(checked.approved.subject, checked.intent)
        except PublicationOutcomeUnknown:
            assert state == "unknown"
    operations = tuple(
        sorted(
            (
                o
                for o in f.base.subject_operations.values()
                if o.operation_type
                in {PREVIEW_OPERATION, PUBLICATION_OPERATION, PUBLICATION_SEND_OPERATION}
            ),
            key=lambda o: o.operation_id,
        )
    )
    tools = tuple(sorted(f.p.database.rows.get(ToolCall, ()), key=lambda t: t.id))
    rows = _Rows((), tools, (), (), (), (), (), (), (), operations)
    registrations = {}
    for tool in tools:
        preview = tool.operation_id == f.p.request.operation_id
        request = f.p.request if preview else f.request
        descriptor = f.base.d.records[tool.capability_id].descriptor()
        assert descriptor.implementation_digest is not None
        assert descriptor.input_schema_checksum is not None
        assert descriptor.output_schema_checksum is not None
        registrations[tool.id] = HistoricalCapabilityRegistration(
            registration_id=tool.id,
            operation_id=tool.operation_id,
            kind="publication_preview" if preview else "publication",
            request_checksum=tool.request_hash,
            capability=request.requirement.capability
            if isinstance(request, TaskPublicationPreviewRequest)
            else request.step.capability,
            implementation_digest=descriptor.implementation_digest,
            input_schema_checksum=descriptor.input_schema_checksum,
            output_schema_checksum=descriptor.output_schema_checksum,
            decision_evidence_id=tool.decision_evidence_id,
            step_key=request.requirement.step_key
            if isinstance(request, TaskPublicationPreviewRequest)
            else request.step.step_key,
            input_revision=request.opening.decision.inputs.context.input_revision
            if isinstance(request, TaskPublicationPreviewRequest)
            else request.decision.inputs.context.input_revision,
            parent_skill_run_id=None,
            created_at=tool.created_at,
            attempts=(),
            results=(),
            result_verification="publication_graph_pending" if not preview else "metadata_only",
        )
    now = datetime.now(UTC)
    template = SimpleNamespace(context=f.base.context, call=f.base.call, now=now)
    source = EvaluationModelFixture.native_source(
        cast(EvaluationModelFixture, template), f.base.receipts[-1].id
    )
    run = source.runs[0]
    preview_op = next(o for o in operations if o.operation_type == PREVIEW_OPERATION)
    assert preview_op.external_receipt is not None
    sent = TaskPublicationPreviewDispatch.model_validate(preview_op.external_receipt["dispatch"])
    target = run.target.model_copy(
        update={
            "namespace": sent.native.binding.namespace,
            "workflow_id": sent.native.binding.workflow_id,
            "run_id": sent.native.binding.run_id,
            "workflow_build_id": sent.native.binding.workflow_build_id,
        }
    )
    preview_activity = EvaluationNativeActivity(
        scheduled_event_id=10,
        activity_id=sent.native.activity_id,
        activity_type="gridcrew.task.agent.publication_preview.v1",
        task_queue="gridcrew.execution.tool.v1",
        input_checksum="a" * 64,
        result_checksum="b" * 64,
        last_started_attempt=1,
        terminal_started_event_id=11,
        state="completed",
        failure_code=None,
        fact=NativePublicationPreviewFact(request=f.p.request, result=preview_ref),
    )
    native = await f.native.native_attempt(checked.approved.binding, f.request)
    write_activity = EvaluationNativeActivity(
        scheduled_event_id=20,
        activity_id=native.activity_id,
        activity_type="gridcrew.task.agent.execute_step.v1",
        task_queue="gridcrew.execution.tool.v1",
        input_checksum="c" * 64,
        result_checksum=None,
        last_started_attempt=1,
        terminal_started_event_id=21,
        state="failed",
        failure_code="native.failure",
        fact=NativeStepFact(request=f.request, result=None),
    )
    source = source.model_copy(
        update={
            "runs": (
                run.model_copy(
                    update={
                        "target": target,
                        "activities": (preview_activity, write_activity),
                        "event_count": 30,
                    }
                ),
            )
        }
    )
    return f, rows, source, registrations, transport
