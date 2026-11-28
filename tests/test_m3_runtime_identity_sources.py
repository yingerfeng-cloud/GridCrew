"""Native PID emission and original sealed-source/OTLP identity algorithms.

SQL, index lookup, blob storage, process/Temporal facts and receiver transport are
explicit memory ports. The real M1/IAM archive encoder/readers and raw SDK PB
decoder run; no actual process closure, service, model or privacy pass is claimed.
"""

import copy
import hashlib
import json
import os
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import InvalidMutation, ResourceNotFound
from gridcrew_application import evaluation_privacy_sealed_sources as m
from gridcrew_application.evaluation_privacy_operations import (
    OwnedM1OperationCapture,
    TemporalOperationOwners,
)
from gridcrew_application.tasks import task_workflow_id
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeRun,
    EvaluationNativeTarget,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_observability import privacy_otlp
from gridcrew_observability.privacy_sealed_host import decode_sealed_host
from gridcrew_temporal_workflows.evaluation_history_wire import TemporalHistoryWire
from opentelemetry.exporter.otlp.proto.common.trace_encoder import encode_spans
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.sdk.trace.export import SpanExporter, SpanExportResult
from temporalio.api.enums.v1 import TaskQueueType
from temporalio.api.taskqueue.v1 import PollerInfo
from temporalio.api.workflowservice.v1 import DescribeTaskQueueResponse

from tests import test_m3_privacy_sealed_sources as codec
from tests.test_m3_privacy_otlp_producer import Wire

type Record = tuple[str, dict[str, Any], bytes]


class Sink:
    def __init__(self) -> None:
        self.rows: list[Record] = []

    def emit(self, kind: str, value: Any, raw: bytes = b"") -> None:
        self.rows.append((kind, copy.deepcopy(dict(value)), raw))


def client_originals(plan: Any) -> list[Record]:
    sink = Sink()
    capture = OwnedM1OperationCapture(sink, TemporalOperationOwners(plan))
    capture.runtime_client_identity("actual-software-sdk-client", "software-native-port")
    return sink.rows


def test_connected_client_emitter_reads_actual_current_pid_and_uid() -> None:
    rows = client_originals(SimpleNamespace(assignments=(), scope=SimpleNamespace()))
    assert len(rows) == 1
    kind, payload, raw = rows[0]
    assert kind == "runtime_native_client" and raw == b""
    assert payload["process_pid"] == os.getpid()
    assert payload["process_uid"] == os.getuid()
    assert datetime.fromisoformat(payload["observed_at"]).utcoffset() is not None


@pytest.mark.parametrize("identity,namespace", [("", "valid"), ("valid", ""), ("bad\n", "valid")])
def test_connected_client_emitter_rejects_unavailable_identity_without_event(
    identity: str, namespace: str
) -> None:
    sink = Sink()
    capture = OwnedM1OperationCapture(
        sink,
        TemporalOperationOwners(
            cast(Any, SimpleNamespace(assignments=(), scope=SimpleNamespace()))
        ),
    )
    with pytest.raises(InvalidMutation):
        capture.runtime_client_identity(identity, namespace)
    assert not sink.rows


def native_case(x: Any, *, run_id: str = "software-native-run") -> EvaluationCaseNativeSources:
    """Typed native metadata memory port; never a real History observation."""
    task = x.record.receipt.tasks[0]
    s = x.record.snapshot.scope
    stamp = datetime.now(UTC)
    target = EvaluationNativeTarget(
        tenant_id=s.tenant_id,
        task_id=task.task_id,
        organization_id=s.organization_id,
        workspace_id=s.workspace_id,
        execution_principal_id=x.record.receipt.created_by,
        namespace="software-native-port",
        workflow_id=task_workflow_id(s.tenant_id, task.task_id),
        run_id=run_id,
        run_generation=1,
        workflow_build_id="software-build",
        input_digest=task.input_digest,
        release_checksum=x.record.snapshot.candidate.checksum,
    )
    run = EvaluationNativeRun(
        target=target,
        status="failed",
        started_at=stamp,
        closed_at=stamp,
        observed_at=stamp,
        next_run_id=None,
        first_run_id=target.run_id,
        started_input_checksum="a" * 64,
        continued_input_checksum=None,
        memo_checksum="a" * 64,
        event_count=1,
        history_bytes=1,
        history_checksum="a" * 64,
        worker_build_ids=(),
        cancel_requested=False,
        activities=(),
        result=None,
        failure_code="software_failure",
    )
    return EvaluationCaseNativeSources(
        run_id=x.record.snapshot.run_id,
        run_checksum=x.record.receipt.checksum,
        round_number=task.round,
        case_id=task.case_id,
        task_id=task.task_id,
        runs=(run,),
    )


def otlp_originals(x: Any, task_id: UUID, mode: str = "valid") -> tuple[list[Record], str]:
    """Real SDK encoding/physical-client ledger; the receiver is a named memory port."""
    records: list[Record] = []
    ledger = privacy_otlp.OtlpWindowLedger(
        str(uuid4()),
        str(uuid4()),
        lambda kind, payload, raw: records.append((kind, dict(payload), raw)),
        enabled=True,
    )
    ledger.open_window(
        str(x.binding.run_id),
        x.binding.source_plan_checksum,
        payload_checksum(x.binding.scope.model_dump(mode="json")),
    )
    client = privacy_otlp.AuditedExportClient(Wire(), ledger, "traces")

    class Exporter(SpanExporter):
        def export(self, spans: Sequence[ReadableSpan]) -> SpanExportResult:
            packet = encode_spans(spans)
            if mode == "unknown_span":
                packet.resource_spans[0].scope_spans[0].spans[0].name = "unapproved-text"
            if mode == "bad_pb":
                client.Export(SimpleNamespace(SerializeToString=lambda: b"\xff"))
            else:
                client.Export(packet)
            return SpanExportResult.SUCCESS

        def force_flush(self, timeout_millis: int = 30000) -> bool:
            return True

        def shutdown(self) -> None:
            pass

    provider = privacy_otlp.local_trace_provider(
        Exporter(), ledger, Resource({"service.name": "gridcrew-worker-agent"})
    )
    try:
        tracer = provider.get_tracer("gridcrew")
        with tracer.start_as_current_span(
            "observation", attributes={"gridcrew.task_id": str(task_id)}
        ) as span:
            ctx = span.get_span_context()
            expected = f"00-{ctx.trace_id:032x}-{ctx.span_id:016x}-01"
            if mode == "shared":
                task, other = x.record.receipt.tasks[:2]
                tenant = x.record.snapshot.scope.tenant_id
                own_workflow = task_workflow_id(tenant, task.task_id)
                for attrs in (
                    {"gridcrew.task_id": str(other.task_id)},
                    {"temporalWorkflowID": task_workflow_id(tenant, other.task_id)},
                    {"temporalWorkflowID": own_workflow, "temporalRunID": str(uuid4())},
                    {"temporalWorkflowID": own_workflow, "temporalNamespace": "other"},
                    {},
                    {"temporalWorkflowID": own_workflow},
                ):
                    with tracer.start_as_current_span("observation", attributes=attrs) as child:
                        if attrs == {"temporalWorkflowID": own_workflow}:
                            child_context = child.get_span_context()
                            expected = f"00-{ctx.trace_id:032x}-{child_context.span_id:016x}-01"
    finally:
        provider.shutdown()
    from gridcrew_observability.metric_privacy import safe_metrics_data
    from opentelemetry.exporter.otlp.proto.common.metrics_encoder import encode_metrics
    from opentelemetry.sdk.metrics import MeterProvider
    from opentelemetry.sdk.metrics.export import MetricExporter, MetricExportResult, MetricsData

    metric_client = privacy_otlp.AuditedExportClient(Wire(), ledger, "metrics")

    class MetricWireExporter(MetricExporter):
        def export(
            self, metrics_data: MetricsData, timeout_millis: float = 10000, **kwargs: Any
        ) -> MetricExportResult:
            metric_client.Export(encode_metrics(safe_metrics_data(metrics_data)))
            return MetricExportResult.SUCCESS

        def force_flush(self, timeout_millis: float = 10000) -> bool:
            return True

        def shutdown(self, timeout_millis: float = 30000, **kwargs: Any) -> None:
            pass

    reader = privacy_otlp.AuditedPeriodicExportingMetricReader(
        MetricWireExporter(), ledger, enabled=True, export_interval_millis=60000
    )
    meters = MeterProvider(
        metric_readers=[reader],
        resource=Resource({"service.name": "gridcrew-worker-agent"}),
        shutdown_on_exit=False,
    )
    try:
        counter = meters.get_meter("gridcrew").create_counter(
            "gridcrew.service.starts", unit="{start}", description="GridCrew service starts"
        )
        counter.add(1, {"gridcrew.service.name": "gridcrew-worker-agent"})
        assert reader.force_flush(timeout_millis=5000) is True
    finally:
        meters.shutdown(timeout_millis=5000)
    requests = [(payload, raw) for kind, payload, raw in records if kind == "request"]
    assert ledger.window is not None
    window = dict(ledger.window)
    ledger.close_window(
        {
            **window,
            "closing_sequence": ledger.sequence,
            "closing_bytes": ledger.total_bytes,
            "requests": [
                {
                    key: payload[key]
                    for key in ("sequence", "kind", "request_bytes", "request_sha256")
                }
                for payload, _ in requests
            ],
            "failed_requests": 0,
            "rejected_requests": 0,
            "receiver_drained": True,
        }
    )
    # Independent receiver facts are explicit test transport data, not an actual
    # listener/receiver proof. Sender bytes themselves came from the real encoder.
    records.append(
        (
            "otlp_receiver",
            {},
            json.dumps(
                {
                    "profile": "gridcrew.local-otlp-receive.v1",
                    "instance": window["receiver_instance"],
                    "receiver_closed": True,
                    "receiver_drained": True,
                    "failed_requests": 0,
                    "rejected_requests": 0,
                    "received_bytes": ledger.total_bytes,
                    "batches": [
                        {
                            "sequence": payload["sequence"],
                            "kind": payload["kind"],
                            "bytes": len(raw),
                            "sha256": hashlib.sha256(raw).hexdigest(),
                        }
                        for payload, raw in requests
                    ],
                }
            ).encode(),
        )
    )
    records.extend(
        (
            "otlp_receiver_request",
            {
                "receiver_instance": window["receiver_instance"],
                "sequence": payload["sequence"],
                "kind": payload["kind"],
                "bytes": len(raw),
                "sha256": hashlib.sha256(raw).hexdigest(),
            },
            raw,
        )
        for payload, raw in requests
    )
    return records, expected


async def fixture(
    *,
    mutation: str | None = None,
    trace_mode: str | None = None,
    poller_mode: str | None = None,
    start_mode: str | None = None,
) -> tuple[Any, EvaluationCaseNativeSources, Any, str | None]:
    x = await codec.prepare()
    native = native_case(x, run_id=str(uuid4())) if start_mode else native_case(x)
    rows = list(x.originals)
    roster = rows[0][3]["processes"]
    owner = next(row for row in roster if row["role"] == "agent")
    producer, epoch = UUID(owner["producer_instance_id"]), UUID(owner["epoch_id"])
    owner["identity"].update(pid=os.getpid(), uid=os.getuid(), ppid=os.getppid())
    for p, e, kind, payload, _ in rows:
        if (p, e, kind) == (producer, epoch, "process_seal"):
            payload["parent_waitpid"].update(pid=os.getpid(), parent_pid=os.getppid())
    rows[-1][3]["roster_checksum"] = payload_checksum(roster)
    _, client, raw = client_originals(SimpleNamespace(assignments=(), scope=SimpleNamespace()))[0]
    if mutation == "pid":
        client["process_pid"] += 1
    elif mutation == "uid":
        client["process_uid"] += 1
    elif mutation == "producer":
        producer, epoch = rows[0][0], rows[0][1]
    elif mutation == "identity":
        client["identity"] = ""
    if mutation != "missing":
        rows.insert(-1, (producer, epoch, "runtime_native_client", client, raw))
    if start_mode:
        from tests.test_m3_pending_task_starts import original

        target = native.runs[0].target
        meta, db_row = original(
            "workflow", target.workflow_id, target.run_id, target.namespace, client["identity"]
        )
        meta.update(run_id=str(native.run_id), task_id=str(native.task_id))
        if start_mode == "foreign_run":
            meta["run_id"] = str(uuid4())
        elif start_mode == "foreign_task":
            meta["task_id"] = str(uuid4())
        elif start_mode == "different_producer":
            producer, epoch = rows[0][0], rows[0][1]
        elif start_mode == "wrong_native_execution":
            meta["native_run_id"] = str(uuid4())
        rows.insert(-1, (producer, epoch, "runtime_native_task_start", meta, db_row))
    if poller_mode is not None:
        api = next(row for row in roster if row["role"] == "api")
        api_ids = (UUID(api["producer_instance_id"]), UUID(api["epoch_id"]))
        api_client = {
            **client,
            "process_pid": api["identity"]["pid"],
            "process_uid": api["identity"]["uid"],
            "identity": "test-api",
        }
        rows.insert(-1, (*api_ids, "runtime_native_client", api_client, b""))
        sink = Sink()
        capture = OwnedM1OperationCapture(
            sink,
            TemporalOperationOwners(
                cast(Any, SimpleNamespace(assignments=(), scope=SimpleNamespace()))
            ),
        )
        worker = PollerInfo(identity=client["identity"])
        worker.worker_version_capabilities.build_id = "observed-build"
        worker.last_access_time.FromDatetime(
            datetime.now(UTC) - timedelta(seconds=120 if poller_mode == "stale" else 0)
        )
        if poller_mode == "other_worker":
            worker.identity = "unobserved-worker"
        capture.runtime_pollers(
            uuid4() if poller_mode == "other_run" else native.run_id,
            "other-namespace" if poller_mode == "other_namespace" else client["namespace"],
            "gridcrew.execution.workflow.v1",
            TaskQueueType.TASK_QUEUE_TYPE_WORKFLOW,
            DescribeTaskQueueResponse(pollers=[worker]).SerializeToString(deterministic=True),
        )
        p, e = (producer, epoch) if poller_mode == "not_api" else api_ids
        kind, metadata, data = sink.rows[0]
        rows.insert(-1, (p, e, kind, metadata, b"\xff" if poller_mode == "broken" else data))
        if poller_mode == "ambiguous":
            worker.worker_version_capabilities.build_id = "other-build"
            rows.insert(
                -1,
                (
                    p,
                    e,
                    kind,
                    metadata,
                    DescribeTaskQueueResponse(pollers=[worker]).SerializeToString(),
                ),
            )
    expected = None
    if trace_mode is not None:
        task_id = uuid4() if trace_mode == "foreign_task" else native.task_id
        trace_rows, expected = otlp_originals(x, task_id, trace_mode)
        rows[-1:-1] = [(producer, epoch, kind, payload, raw) for kind, payload, raw in trace_rows]
    x.originals = tuple(rows)
    token = await codec.encode(x)
    protected, _ = await codec.reader(x, token)

    class Queries:
        async def _read(self, subject: Any, run_id: UUID) -> Any:
            assert subject == x.x.f.subject
            if run_id != x.record.receipt.run_id:
                raise ResourceNotFound("Memory SQL Run query has no such original Run")
            return x.record

    reader = m.SealedPrivacySupplementReader(
        protected,
        Queries(),
        None,
        None,
        x.artifacts,
        decode_sealed_host,
        environment="test",
        wire=TemporalHistoryWire(),
    )
    return x, native, reader, expected


async def test_server_selected_original_codec_and_current_M1_IAM_supply_exact_identity() -> None:
    x, native, reader, _ = await fixture()
    result = await reader.history_runtime_sources(x.x.f.subject, native)
    assert len(result) == 1
    assert result[0].namespace == native.runs[0].target.namespace
    assert result[0].worker_identities == ("actual-software-sdk-client",)
    assert result[0].client_identities == ("actual-software-sdk-client",)
    assert result[0].traceparents == ()


@pytest.mark.parametrize("mutation", ["pid", "uid", "producer", "identity"])
async def test_original_client_cannot_be_rebound_to_another_native_process(mutation: str) -> None:
    x, native, reader, _ = await fixture(mutation=mutation)
    with pytest.raises(InvalidMutation):
        await reader.history_runtime_sources(x.x.f.subject, native)


async def test_no_native_client_original_never_fills_identity_from_history() -> None:
    x, native, reader, _ = await fixture(mutation="missing")
    assert await reader.history_runtime_sources(x.x.f.subject, native) == ()


@pytest.mark.parametrize(
    "mode",
    [
        "fresh",
        "stale",
        "other_worker",
        "other_run",
        "other_namespace",
        "not_api",
        "broken",
        "ambiguous",
    ],
)
async def test_registered_queue_response_needs_its_own_api_run_worker_and_clock(mode: str) -> None:
    x, native, reader, _ = await fixture(poller_mode=mode)
    if mode in {"other_run", "other_namespace", "not_api", "broken", "ambiguous"}:
        with pytest.raises(InvalidMutation):
            await reader.history_runtime_sources(x.x.f.subject, native)
        return
    (source,) = await reader.history_runtime_sources(x.x.f.subject, native)
    assert [(p.identity, p.task_queue, p.queue_type, p.build_id) for p in source.pollers] == (
        [
            (
                "actual-software-sdk-client",
                "gridcrew.execution.workflow.v1",
                "workflow",
                "observed-build",
            )
        ]
        if mode == "fresh"
        else []
    )


@pytest.mark.parametrize(
    "mode", ["valid", "foreign_run", "foreign_task", "different_producer", "wrong_native_execution"]
)
async def test_only_the_owned_original_window_supplies_a_pending_start(mode: str) -> None:
    x, native, reader, _ = await fixture(start_mode=mode)
    if mode != "valid":
        with pytest.raises(InvalidMutation):
            await reader.history_runtime_sources(x.x.f.subject, native)
        return
    (runtime,) = await reader.history_runtime_sources(x.x.f.subject, native)
    assert len(runtime.task_starts) == 1
    assert runtime.task_starts[0].worker == "actual-software-sdk-client"
    assert runtime.task_starts[0].scheduled_event_id == 2


async def test_another_run_or_native_checksum_cannot_reuse_source_selection() -> None:
    x, native, reader, _ = await fixture()
    with pytest.raises(ResourceNotFound):
        await reader.history_runtime_sources(
            x.x.f.subject, native.model_copy(update={"run_id": uuid4()})
        )
    with pytest.raises(InvalidMutation):
        await reader.history_runtime_sources(
            x.x.f.subject, native.model_copy(update={"run_checksum": "b" * 64})
        )


async def test_actual_published_sdk_span_task_attribute_supplies_traceparent() -> None:
    x, native, reader, expected = await fixture(trace_mode="valid")
    snapshot = await reader._sealed.read_run(x.x.f.subject, x.record)
    report = reader._sealed.decoded_host(snapshot, decode_sealed_host)
    assert "http_native_window_unavailable" in report.unavailable_codes
    result = await reader.history_runtime_sources(x.x.f.subject, native)
    assert result[0].traceparents == (expected,)


async def test_published_trace_for_foreign_task_is_rejected() -> None:
    x, native, reader, _ = await fixture(trace_mode="foreign_task")
    with pytest.raises(InvalidMutation):
        await reader.history_runtime_sources(x.x.f.subject, native)


async def test_shared_trace_limits_each_task_to_its_own_span_or_native_execution() -> None:
    x, native, reader, expected = await fixture(trace_mode="shared")
    (source,) = await reader.history_runtime_sources(x.x.f.subject, native)
    assert expected in source.traceparents
    assert len(source.traceparents) == 2


@pytest.mark.parametrize("mode", ["bad_pb", "unknown_span"])
async def test_invalid_published_otlp_never_provides_history_traceparents(mode: str) -> None:
    x, native, reader, _ = await fixture(trace_mode=mode)
    result = await reader.history_runtime_sources(x.x.f.subject, native)
    assert result[0].client_identities == ("actual-software-sdk-client",)
    assert result[0].traceparents == ()


async def test_current_archive_read_revocation_cannot_reuse_original_identity() -> None:
    x, native, reader, _ = await fixture()
    x.iam.denied.add("evidence:read")
    from gridcrew_application import AuthorizationDenied

    with pytest.raises(AuthorizationDenied):
        await reader.history_runtime_sources(x.x.f.subject, native)
