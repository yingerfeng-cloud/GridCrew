"""Owned temporary Temporal only; raw headers, actual spans and strict Replay."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any, NoReturn

import pytest
from google.protobuf.message import Message
from gridcrew_temporal_workflows.tracing import GridCrewTracingInterceptor
from opentelemetry import baggage, context, trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import NonRecordingSpan, NoOpTracer, SpanContext, TraceFlags, TraceState
from temporalio import activity, workflow
from temporalio.api.common.v1 import Header, Payload
from temporalio.client import (
    Client,
    OutboundInterceptor,
    StartWorkflowInput,
    WorkflowHandle,
    WorkflowHistory,
)
from temporalio.client import (
    Interceptor as ClientInterceptor,
)
from temporalio.common import RetryPolicy
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.converter import PayloadConverter
from temporalio.exceptions import ApplicationError
from temporalio.testing import WorkflowEnvironment
from temporalio.worker import (
    ContinueAsNewInput,
    Interceptor,
    Replayer,
    SignalChildWorkflowInput,
    SignalExternalWorkflowInput,
    StartActivityInput,
    StartChildWorkflowInput,
    StartLocalActivityInput,
    Worker,
    WorkflowInboundInterceptor,
    WorkflowInterceptorClassInput,
    WorkflowOutboundInterceptor,
)

_HEADER = "_tracer-data"
_MARKER = "m3-synthetic-protected-trace-value"
_BUSINESS = "synthetic-business-header"
_ACTIVITY = "m3.trace.boundary.probe"


def _payload(value: object) -> Payload:
    return PayloadConverter.default.to_payloads([value])[0]


@pytest.fixture
def trace_test_server() -> str:
    return str(Path(".tools/temporal-test-server/temporal-test-server-sdk-python-1.30.0").resolve())


def _seed(input: Any) -> None:
    input.headers = {
        **input.headers,
        _HEADER: _payload({"baggage": _MARKER, "tracestate": _MARKER}),
        _BUSINESS: _payload({"revision": 1}),
    }


class _SeedClientOutbound(OutboundInterceptor):
    def __init__(self, next: OutboundInterceptor, malformed: bool) -> None:
        super().__init__(next)
        self.malformed = malformed

    async def start_workflow(self, input: StartWorkflowInput) -> WorkflowHandle[Any, Any]:
        _seed(input)
        if self.malformed:
            input.headers = {**input.headers, _HEADER: Payload(data=b"{" + b" " * 8192)}
        return await super().start_workflow(input)


class _SeedClient(ClientInterceptor):
    def __init__(self, *, malformed: bool = False) -> None:
        self.malformed = malformed

    def intercept_client(self, next: OutboundInterceptor) -> OutboundInterceptor:
        return _SeedClientOutbound(next, self.malformed)


class _SeedWorkflowOutbound(WorkflowOutboundInterceptor):
    def start_activity(self, input: StartActivityInput) -> workflow.ActivityHandle[Any]:
        _seed(input)
        return super().start_activity(input)

    def start_local_activity(self, input: StartLocalActivityInput) -> workflow.ActivityHandle[Any]:
        _seed(input)
        return super().start_local_activity(input)

    async def start_child_workflow(
        self, input: StartChildWorkflowInput
    ) -> workflow.ChildWorkflowHandle[Any, Any]:
        _seed(input)
        return await super().start_child_workflow(input)

    async def signal_child_workflow(self, input: SignalChildWorkflowInput) -> None:
        _seed(input)
        await super().signal_child_workflow(input)

    async def signal_external_workflow(self, input: SignalExternalWorkflowInput) -> None:
        _seed(input)
        await super().signal_external_workflow(input)

    def continue_as_new(self, input: ContinueAsNewInput) -> NoReturn:
        _seed(input)
        super().continue_as_new(input)


class _SeedWorkflowInbound(WorkflowInboundInterceptor):
    def init(self, outbound: WorkflowOutboundInterceptor) -> None:
        super().init(_SeedWorkflowOutbound(outbound))


class _SeedWorkflow(Interceptor):
    def workflow_interceptor_class(
        self, input: WorkflowInterceptorClassInput
    ) -> type[WorkflowInboundInterceptor]:
        return _SeedWorkflowInbound


class _Activities:
    def __init__(self) -> None:
        self.observed: list[tuple[str, int, int, int]] = []

    @activity.defn(name=_ACTIVITY)
    async def probe(self, label: str) -> str:
        span = trace.get_current_span().get_span_context()
        self.observed.append(
            (label, activity.info().attempt, len(baggage.get_all()), len(span.trace_state))
        )
        if label == "parent" and activity.info().attempt == 1:
            raise ApplicationError("one synthetic retry", type="TraceBoundaryRetry")
        return "ok"


@workflow.defn
class _BoundaryChild:
    def __init__(self) -> None:
        self.signals = 0

    @workflow.signal
    def proceed(self) -> None:
        self.signals += 1

    @workflow.run
    async def run(self) -> str:
        await workflow.wait_condition(lambda: self.signals == 2)
        result = await workflow.execute_activity(
            _ACTIVITY, "child", result_type=str, start_to_close_timeout=timedelta(seconds=5)
        )
        assert isinstance(result, str)
        return result


@workflow.defn
class _BoundaryWorkflow:
    def __init__(self) -> None:
        self.signaled = False
        self.approved = False

    @workflow.signal
    def proceed(self) -> None:
        self.signaled = True

    @workflow.update
    def approve(self) -> str:
        self.approved = True
        return "accepted"

    @workflow.query
    def phase(self) -> bool:
        return self.approved

    @workflow.run
    async def run(self, generation: int) -> str:
        if generation == 0:
            await workflow.wait_condition(lambda: self.signaled and self.approved)
            assert (
                await workflow.execute_activity(
                    _ACTIVITY,
                    "parent",
                    result_type=str,
                    start_to_close_timeout=timedelta(seconds=5),
                    retry_policy=RetryPolicy(
                        initial_interval=timedelta(milliseconds=1), maximum_attempts=2
                    ),
                )
                == "ok"
            )
            assert (
                await workflow.execute_local_activity(
                    _ACTIVITY, "local", result_type=str, start_to_close_timeout=timedelta(seconds=5)
                )
                == "ok"
            )
            child = await workflow.start_child_workflow(
                _BoundaryChild.run, id=workflow.info().workflow_id + "-child"
            )
            await child.signal(_BoundaryChild.proceed)
            await workflow.get_external_workflow_handle(child.id).signal("proceed")
            assert await child == "ok"
            workflow.continue_as_new(1)
        assert (
            await workflow.execute_activity(
                _ACTIVITY, "continued", result_type=str, start_to_close_timeout=timedelta(seconds=5)
            )
            == "ok"
        )
        return "done"


def _headers(message: Message) -> Iterator[Header]:
    if isinstance(message, Header):
        yield message
    for field, value in message.ListFields():
        if field.message_type is None:
            continue
        if field.message_type.GetOptions().map_entry:
            for child in value.values():
                if isinstance(child, Message):
                    yield from _headers(child)
        elif field.is_repeated:
            for child in value:
                yield from _headers(child)
        else:
            yield from _headers(value)


async def _histories(client: Client, handle: WorkflowHandle[Any, Any]) -> list[WorkflowHistory]:
    assert handle.first_execution_run_id is not None
    first = await client.get_workflow_handle(
        handle.id, run_id=handle.first_execution_run_id
    ).fetch_history()
    continued = next(
        event.workflow_execution_continued_as_new_event_attributes.new_execution_run_id
        for event in first.events
        if event.HasField("workflow_execution_continued_as_new_event_attributes")
    )
    child = next(
        event.child_workflow_execution_started_event_attributes.workflow_execution
        for event in first.events
        if event.HasField("child_workflow_execution_started_event_attributes")
    )
    return [
        first,
        await client.get_workflow_handle(handle.id, run_id=continued).fetch_history(),
        await client.get_workflow_handle(child.workflow_id, run_id=child.run_id).fetch_history(),
    ]


@pytest.mark.parametrize(
    "mode", ["strict", "legacy_ingress", "legacy_replay", "invalid_ingress", "no_parent"]
)
async def test_raw_headers_activity_child_signals_update_query_continuation_and_legacy_replay(
    mode: str,
    trace_test_server: str,
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = NoOpTracer() if mode == "no_parent" else provider.get_tracer("m3-trace-probe")
    platform = GridCrewTracingInterceptor(tracer, always_create_workflow_spans=mode != "no_parent")
    legacy = TracingInterceptor(tracer, always_create_workflow_spans=True)
    client_interceptors: list[ClientInterceptor] = [
        _SeedClient(malformed=mode == "invalid_ingress")
    ]
    if mode != "invalid_ingress":
        client_interceptors.append(legacy if mode.startswith("legacy") else platform)
    worker_trace = legacy if mode == "legacy_replay" else platform
    ctx = baggage.set_baggage("protected", _MARKER, Context())
    if mode != "no_parent":
        ctx = trace.set_span_in_context(
            NonRecordingSpan(
                SpanContext(
                    int("1" * 32, 16),
                    int("2" * 16, 16),
                    False,
                    TraceFlags(1),
                    TraceState([("protected", _MARKER)]),
                )
            ),
            ctx,
        )
    token = context.attach(ctx)
    activities = _Activities()
    try:
        async with await WorkflowEnvironment.start_time_skipping(
            test_server_existing_path=trace_test_server
        ) as env:
            client_config = env.client.config()
            client_config["interceptors"] = client_interceptors
            client = Client(**client_config)
            worker_config = env.client.config()
            worker_config["interceptors"] = [worker_trace]
            worker_client = Client(**worker_config)
            async with Worker(
                worker_client,
                task_queue="m3-trace-boundary",
                workflows=[_BoundaryWorkflow, _BoundaryChild],
                activities=[activities.probe],
                interceptors=[] if mode == "legacy_replay" else [_SeedWorkflow()],
            ):
                handle = await client.start_workflow(
                    _BoundaryWorkflow.run, 0, id="m3-trace-" + mode, task_queue="m3-trace-boundary"
                )
                assert await handle.query(_BoundaryWorkflow.phase) is False
                assert await handle.execute_update(_BoundaryWorkflow.approve) == "accepted"
                await handle.signal(_BoundaryWorkflow.proceed)
                assert await handle.result() == "done"
                histories = await _histories(client, handle)

            labels = [(row[0], row[1]) for row in activities.observed]
            assert labels == [
                ("parent", 1),
                ("parent", 2),
                ("local", 1),
                ("child", 1),
                ("continued", 1),
            ]
            if mode == "legacy_replay":
                assert all(row[2:] == (1, 1) for row in activities.observed)
            else:
                assert all(row[2:] == (0, 0) for row in activities.observed)
            raw_before = [tuple(event.SerializeToString() for event in h.events) for h in histories]
            header_sets = [
                list((event, header) for event in h.events for header in _headers(event))
                for h in histories
            ]
            assert all(header_sets)
            checked = 0
            for run_index, headers in enumerate(header_sets):
                for event, carrier in headers:
                    if _HEADER not in carrier.fields:
                        continue
                    checked += 1
                    payload = carrier.fields[_HEADER]
                    is_legacy_ingress = (
                        run_index == 0
                        and mode in {"legacy_ingress", "invalid_ingress"}
                        and (
                            event.HasField("workflow_execution_started_event_attributes")
                            or event.HasField("workflow_execution_signaled_event_attributes")
                            or event.HasField("workflow_execution_update_accepted_event_attributes")
                        )
                    )
                    if mode == "legacy_replay" or is_legacy_ingress:
                        assert _MARKER.encode() in payload.data or mode == "invalid_ingress"
                    else:
                        assert mode != "no_parent"
                        actual = PayloadConverter.default.from_payloads([payload])[0]
                        assert set(actual) == {"traceparent"}
                        assert len(actual["traceparent"]) == 55
                        assert _MARKER.encode() not in payload.data
            # A missing/invalid root has no CAN trace header; SDK's optional
            # orphan spans still trace the actual activity/child starts.
            signals = [
                event.workflow_execution_signaled_event_attributes
                for history in histories
                for event in history.events
                if event.HasField("workflow_execution_signaled_event_attributes")
            ]
            assert len(signals) == 3
            signal_carriers = sum(_HEADER in signal.header.fields for signal in signals)
            expected_headers = (
                0
                if mode == "no_parent"
                else (6 if mode == "invalid_ingress" else 9) + signal_carriers
            )
            assert checked == expected_headers, "\n".join(
                f"{event.WhichOneof('attributes')}: {sorted(carrier.fields)}"
                for headers in header_sets
                for event, carrier in headers
            )
            for history in histories:
                scheduled = [
                    event.activity_task_scheduled_event_attributes
                    for event in history.events
                    if event.HasField("activity_task_scheduled_event_attributes")
                ]
                if mode != "legacy_replay":
                    assert all(_BUSINESS in event.header.fields for event in scheduled)

            spans_before = len(exporter.get_finished_spans())
            for history in histories:
                await Replayer(
                    workflows=[_BoundaryWorkflow, _BoundaryChild],
                    interceptors=[platform, _SeedWorkflow()],
                ).replay_workflow(history)
            assert activities.observed and labels == [
                (row[0], row[1]) for row in activities.observed
            ]
            assert len(exporter.get_finished_spans()) == spans_before
            assert raw_before == [
                tuple(event.SerializeToString() for event in h.events) for h in histories
            ]
            if mode == "strict":
                spans = exporter.get_finished_spans()
                by_id = {span.context.span_id: span for span in spans if span.context is not None}
                for span in spans:
                    if span.name == "RunActivity:m3.trace.boundary.probe":
                        assert span.parent is not None
                        assert (
                            by_id[span.parent.span_id].name
                            == "StartActivity:m3.trace.boundary.probe"
                            or by_id[span.parent.span_id].name
                            == "StartLocalActivity:m3.trace.boundary.probe"
                        )
                assert any(span.name == "QueryWorkflow:phase" for span in spans)
                assert any(span.name == "HandleUpdate:approve" and span.links for span in spans)
                signal_spans = [span for span in spans if span.name == "HandleSignal:proceed"]
                assert len(signal_spans) == 3
                # SDK signal carriers are optional. Require exact agreement
                # between real History and handler links, not a guessed absence.
                # Every present carrier was checked above for trace-only bytes.
                assert sum(bool(span.links) for span in signal_spans) == signal_carriers
                assert {span.context.trace_id for span in spans if span.context} == {
                    int("1" * 32, 16)
                }
                # Client-side in-process spans can retain their caller context;
                # the existing export privacy view filters that separately.
                # Every worker-side span has crossed this new header boundary.
                assert all(
                    not span.context.trace_state
                    for span in spans
                    if span.context and span.name.startswith(("RunActivity:", "RunWorkflow:"))
                )
    finally:
        context.detach(token)
        provider.shutdown()
