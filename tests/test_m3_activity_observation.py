"""Actual telemetry adapters over explicit software Activity and input ports; no model calls."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from gridcrew_contracts.cognition import CognitiveStepResult, ModelInvocationReference
from gridcrew_contracts.employee_publications import (
    PUBLICATION_COMMIT,
    EmployeePublicationReceipt,
    PublicationWorkflowReference,
    publication_command_id,
)
from gridcrew_contracts.evaluation_workflow import (
    EVALUATION_SAVE,
    EvaluationWorkflowReference,
    EvaluationWorkflowResult,
    evaluation_command_id,
)
from gridcrew_observability.activity import ActivityTelemetry
from gridcrew_observability.privacy import PrivacySpanExporter, safe_attributes, safe_span_name
from gridcrew_temporal_workflows.activity_observation import (
    OPERATIONS,
    ActivityObservationInterceptor,
    uuid_references,
)
from gridcrew_temporal_workflows.model_execution import COGNITIVE_ACTIVITY_NAME
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import (
    HistogramDataPoint,
    InMemoryMetricReader,
    NumberDataPoint,
)
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from temporalio import activity
from temporalio.worker import ActivityInboundInterceptor, ExecuteActivityInput

from tests.fixtures.m3_cognitive_invocation import CognitiveInvocationFixture

MARKER = "m3-synthetic-private-observation-marker"


@pytest.mark.parametrize("name,operation", tuple(OPERATIONS.items()))
def test_registered_activity_names_survive_the_privacy_boundary(name: str, operation: str) -> None:
    custom = f"gridcrew.activity.{operation}"
    assert safe_span_name(custom) == custom
    assert safe_span_name(f"RunActivity:{name}") == f"RunActivity:{name}"
    assert safe_attributes({"operation": operation}) == {"operation": operation}
    assert safe_span_name(f"{custom}.{MARKER}") == "observation"
    assert safe_span_name(f"RunActivity:{name}.{MARKER}") == "temporal.observation"


class Delegate(ActivityInboundInterceptor):
    def __init__(self, result: object, error: BaseException | None) -> None:
        self.result, self.error, self.calls = result, error, 0

    async def execute_activity(self, input: ExecuteActivityInput) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return self.result


@pytest.mark.parametrize("family", ["cognition", "evaluation", "publication"])
@pytest.mark.parametrize("outcome", ["completed", "failed", "cancelled"])
async def test_m3_attempt_parent_references_privacy_and_actual_outcomes(
    monkeypatch: pytest.MonkeyPatch, family: str, outcome: str
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    tenant, run, operation = f.prepared.request.context.scope.tenant_id, uuid4(), uuid4()
    evaluation = EvaluationWorkflowReference(
        tenant_id=tenant,
        run_id=run,
        run_checksum="b" * 64,
        command_id=evaluation_command_id(run),
    )
    publication = PublicationWorkflowReference(
        tenant_id=tenant,
        operation_id=operation,
        release_id=uuid4(),
        request_checksum="b" * 64,
        command_id=publication_command_id(operation),
    )
    cognition = CognitiveStepResult(
        invocation=ModelInvocationReference(
            call_id=f.call.id,
            request_hash=f.prepared.request.request_hash,
            state="unknown",
            receipt_id=uuid4(),
            reason_code="model.call.unknown",
        )
    )
    name, request, result = {
        "cognition": (COGNITIVE_ACTIVITY_NAME, f.prepared.request, cognition),
        "evaluation": (
            EVALUATION_SAVE,
            evaluation,
            EvaluationWorkflowResult(
                reference=evaluation,
                journal_collection_id=uuid4(),
                result_id=uuid4(),
                result_checksum="c" * 64,
                evidence_id=uuid4(),
            ),
        ),
        "publication": (
            PUBLICATION_COMMIT,
            publication,
            EmployeePublicationReceipt(
                reference=publication,
                employee_id=uuid4(),
                gate_id=uuid4(),
                decision="failed",
                reasons=("evaluation_not_passed",),
                proof_checksum="c" * 64,
                publication_id=None,
                completed_at=datetime.now(UTC),
            ),
        ),
    }[family]
    error = (
        None
        if outcome == "completed"
        else asyncio.CancelledError(MARKER)
        if outcome == "cancelled"
        else RuntimeError(MARKER)
    )
    reader = InMemoryMetricReader()
    meters = MeterProvider(metric_readers=[reader])
    exporter = InMemorySpanExporter()
    traces = TracerProvider()
    traces.add_span_processor(SimpleSpanProcessor(PrivacySpanExporter(exporter)))
    tracer = traces.get_tracer("m3-software-observation")
    telemetry = ActivityTelemetry(tracer, meters.get_meter("m3-software-observation"))
    monkeypatch.setattr(
        activity,
        "info",
        lambda: SimpleNamespace(
            activity_type=name,
            activity_id="activity-1",
            workflow_id="workflow-1",
            workflow_run_id=str(run),
            workflow_namespace="software",
            attempt=2,
        ),
    )
    delegate = Delegate(result, error)
    inbound = ActivityObservationInterceptor(telemetry).intercept_activity(delegate)
    try:
        with tracer.start_as_current_span("RunActivity:" + name) as parent:
            arguments = ExecuteActivityInput(
                fn=lambda: None, args=[request, {"body": MARKER}], executor=None, headers={}
            )
            if error is None:
                assert await inbound.execute_activity(arguments) is result
            else:
                with pytest.raises(type(error)) as raised:
                    await inbound.execute_activity(arguments)
                assert raised.value is error
        assert delegate.calls == 1
        span = exporter.get_finished_spans()[0]
        assert span.parent is not None and span.parent.span_id == parent.get_span_context().span_id
        assert span.name == "gridcrew.activity." + OPERATIONS[name]
        assert span.attributes is not None
        assert span.attributes["gridcrew.tenant_id"] == str(tenant)
        assert span.attributes["gridcrew.activity.outcome"] == outcome
        assert span.attributes["temporalRunID"] == str(run)
        assert (span.status.status_code is StatusCode.ERROR) is (error is not None)
        assert span.status.description is None and not span.events
        assert MARKER not in span.to_json()
        if family == "cognition":
            assert span.attributes["gridcrew.task_id"] == str(f.prepared.request.context.owner_id)
            assert ("gridcrew.call_id" in span.attributes) is (error is None)
            if error is None:
                assert span.attributes["gridcrew.call_id"] == str(f.call.id)
                assert span.attributes["gridcrew.receipt_id"] == str(
                    cognition.invocation.receipt_id
                )
                assert cognition.invocation.state == "unknown"
        elif family == "evaluation":
            assert span.attributes["gridcrew.run_id"] == str(run)
            assert ("gridcrew.result_id" in span.attributes) is (error is None)
        else:
            assert span.attributes["gridcrew.release_id"] == str(publication.release_id)
            assert span.attributes["gridcrew.operation_id"] == str(operation)
        data = reader.get_metrics_data()
        assert data is not None
        points = {
            metric.name: tuple(metric.data.data_points)
            for resource in data.resource_metrics
            for scope in resource.scope_metrics
            for metric in scope.metrics
        }
        attempts = points["gridcrew.activity.attempts"]
        assert len(attempts) == 1 and isinstance(attempts[0], NumberDataPoint)
        assert attempts[0].value == 1
        assert attempts[0].attributes == {"operation": OPERATIONS[name], "outcome": outcome}
        for values in points.values():
            assert len(values) == 1
            assert isinstance(values[0], (HistogramDataPoint, NumberDataPoint))
            assert set(values[0].attributes or ()) <= {"operation", "outcome"}
        retries = points["gridcrew.activity.retries"]
        assert isinstance(retries[0], NumberDataPoint) and retries[0].value == 1
    finally:
        traces.shutdown()
        meters.shutdown()
        await f.http.aclose()


async def test_model_owner_is_a_task_reference_only_for_an_actual_task_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    f = CognitiveInvocationFixture(monkeypatch)
    context = f.prepared.request.context
    assert uuid_references(context)["gridcrew.task_id"] == str(context.owner_id)
    for owner_type in ("evaluation", "publication"):
        value = context.model_copy(update={"owner_type": owner_type})
        assert "gridcrew.task_id" not in uuid_references(value)
    assert uuid_references({"call_id": uuid4(), "context": context, "body": MARKER}) == {}
    assert uuid_references(SimpleNamespace(call_id=uuid4(), context=context)) == {}
    assert safe_attributes({"gridcrew.call_id": MARKER, "gridcrew.execution_id": [MARKER]}) == {}
    await f.http.aclose()
