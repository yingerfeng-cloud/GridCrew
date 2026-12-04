import pytest
from gridcrew_observability import parse_gridcrew_metrics


def test_prometheus_query_keeps_only_gridcrew_metrics_and_safe_labels() -> None:
    payload = """
# HELP gridcrew_authorization_decisions_total decisions
gridcrew_authorization_decisions_total{actor_type="human",result="denied",tenant_id="secret"} 2
gridcrew_artifact_operations_total{operation="upload",result="success",filename="secret.txt"} 1
python_gc_objects_collected_total{generation="0"} 999
gridcrew_events_backlog{status="pending"} NaN
"""

    samples = parse_gridcrew_metrics(payload)

    assert [sample.name for sample in samples] == [
        "gridcrew_authorization_decisions_total",
        "gridcrew_artifact_operations_total",
    ]
    assert samples[0].labels == {"actor_type": "human", "result": "denied"}
    assert samples[1].labels == {"operation": "upload", "result": "success"}


def test_worker_health_metrics_keep_only_bounded_roles_and_no_execution_labels() -> None:
    samples = parse_gridcrew_metrics(
        'gridcrew_worker_poll_ready{worker_role="tool",task_id="secret",run_id="secret"} 1\n'
        'gridcrew_worker_poll_ready{worker_role="secret",tenant_id="secret"} 0\n'
        'gridcrew_worker_poll_observation_age_seconds{worker_role="agent"} 2\n'
    )
    assert samples[0].labels == {"worker_role": "tool"}
    assert samples[1].labels == {}
    assert samples[2].labels == {"worker_role": "agent"}


def test_busy_histograms_do_not_hide_actual_worker_and_retry_observations() -> None:
    payload = "\n".join(
        [
            f'gridcrew_activity_duration_seconds_bucket{{operation="task.prepare",le="{i}"}} 1'
            for i in range(700)
        ]
        + [f'gridcrew_http_server_requests_total{{http_route="/test/{i}"}} 1' for i in range(700)]
        + [
            'gridcrew_worker_poll_ready{worker_role="agent"} 1',
            'gridcrew_worker_poll_ready{worker_role="tool"} 1',
            'gridcrew_worker_poll_ready{worker_role="artifact"} 1',
            'gridcrew_activity_retries_total{operation="smoke.database"} 1',
        ]
    )
    samples = parse_gridcrew_metrics(payload)
    assert len(samples) == 500
    assert {
        sample.labels.get("worker_role")
        for sample in samples
        if sample.name == "gridcrew_worker_poll_ready"
    } == {"agent", "tool", "artifact"}
    assert any(
        sample.name == "gridcrew_activity_retries_total" and sample.value == 1 for sample in samples
    )
    assert all("le" not in sample.labels for sample in samples)


def test_direct_parser_has_the_same_payload_bound_as_the_query_adapter() -> None:
    with pytest.raises(ValueError, match="one MiB"):
        parse_gridcrew_metrics("x" * (1024 * 1024 + 1))


def test_model_metrics_preserve_finite_dimensions_and_histogram_boundaries() -> None:
    samples = parse_gridcrew_metrics(
        'gridcrew_model_exchange_attempts_total{provider="bailian",outcome="received"} 2\n'
        'gridcrew_model_usage_unknown_total{provider="ark",token_kind="input"} 1\n'
        'gridcrew_model_cost_unknown_total{provider="ark"} 1\n'
        'gridcrew_model_exchange_duration_seconds_sum{provider="bailian",outcome="received"} 0.12\n'
        'gridcrew_model_reported_tokens_bucket{provider="ark",token_kind="output",le="+Inf"} 2\n'
        'gridcrew_model_reported_cost_sum{provider="bailian",'
        'cost_status="estimated",currency="CNY"} 0.001\n',
        include_model=True,
    )
    assert len(samples) == 6
    assert samples[4].labels == {"provider": "ark", "token_kind": "output", "le": "+Inf"}
    assert samples[5].value == 0.001 and samples[5].labels["cost_status"] == "estimated"


@pytest.mark.parametrize(
    "line",
    [
        'gridcrew_model_exchange_attempts_total{provider="private",outcome="received"} 1',
        'gridcrew_model_exchange_attempts_total{provider="ark",outcome="private"} 1',
        'gridcrew_model_exchange_attempts_total{provider="ark",'
        'outcome="unknown",call_id="private"} 1',
        'gridcrew_model_exchange_attempts_total{provider="ark",provider="ark",outcome="unknown"} 1',
        'gridcrew_model_exchange_attempts_total{provider="ark",outcome="unknown",malformed} 1',
        'gridcrew_model_exchange_attempts_total{provider="ark",outcome="unknown"} -1',
        'gridcrew_model_reported_cost_sum{provider="ark",cost_status="unknown",currency="CNY"} 0',
        'gridcrew_model_reported_tokens_bucket{provider="ark",token_kind="input",le="private"} 1',
        'gridcrew_model_reported_tokens_bucket{provider="ark",token_kind="input",le="1e1000"} 1',
        'gridcrew_model_reported_tokens_bucket{provider="ark",token_kind="input"} 1',
        'gridcrew_model_unknown_metric{provider="ark"} 1',
    ],
)
def test_model_invalid_points_are_rejected_without_becoming_aggregates(line: str) -> None:
    assert parse_gridcrew_metrics(line, include_model=True) == ()


def test_model_locked_collector_metadata_keeps_service_and_omits_process_identity() -> None:
    labels = (
        'provider="bailian",outcome="received",job="gridcrew-worker-agent",'
        'instance="01234567-89ab-cdef-0123-456789abcdef",otel_scope_name="gridcrew",'
        'otel_scope_version="",otel_scope_schema_url=""'
    )
    points = parse_gridcrew_metrics(
        f"gridcrew_model_exchange_attempts_total{{{labels}}} 1", include_model=True
    )
    assert len(points) == 1 and points[0].labels == {
        "provider": "bailian",
        "outcome": "received",
        "service_name": "gridcrew-worker-agent",
    }
    invalid = labels.replace("gridcrew-worker-agent", "private")
    assert (
        parse_gridcrew_metrics(
            f"gridcrew_model_exchange_attempts_total{{{invalid}}} 1", include_model=True
        )
        == ()
    )


def test_default_tenant_diagnostic_view_omits_all_cross_tenant_model_aggregates() -> None:
    payload = (
        'gridcrew_model_reported_cost_sum{provider="ark",cost_status="actual",currency="CNY"} 1\n'
        'gridcrew_model_reported_tokens_sum{provider="ark",token_kind="input"} 8000\n'
        'gridcrew_model_exchange_attempts_total{provider="ark",outcome="received"} 2\n'
        'gridcrew_worker_poll_ready{worker_role="agent"} 1\n'
    )
    public = parse_gridcrew_metrics(payload)
    assert len(public) == 1 and public[0].name == "gridcrew_worker_poll_ready"
    private = parse_gridcrew_metrics(payload, include_model=True)
    assert len(private) == 4 and private[-1] == public[0]


@pytest.mark.parametrize(
    "line",
    [
        'gridcrew_m2_workflow_phase{phase="task-uuid"} 1',
        'gridcrew_m2_workflow_phase{phase="waiting_input",task_id="secret"} 1',
        'gridcrew_m2_workflow_phase{phase="waiting_input",phase="waiting_approval"} 1',
        'gridcrew_m2_workflow_phase{phase="waiting_input",malformed} 1',
        'gridcrew_m2_workflow_runs{status="pending"} 1',
        "gridcrew_m2_compensation_pending -1",
        "gridcrew_m2_compensation_pending NaN",
        "gridcrew_m2_unknown_metric 1",
    ],
)
def test_m2_invalid_sample_is_rejected_whole_not_relabelled_as_an_aggregate(line: str) -> None:
    assert parse_gridcrew_metrics(line) == ()


def test_m2_locked_collector_metadata_preserves_service_not_instance_uuid() -> None:
    labels = (
        'component="transport",job="gridcrew-api",'
        'instance="01234567-89ab-cdef-0123-456789abcdef",otel_scope_name="gridcrew",'
        'otel_scope_version="",otel_scope_schema_url=""'
    )
    samples = parse_gridcrew_metrics(f"gridcrew_m2_observation_available{{{labels}}} 1")
    assert samples[0].labels == {"component": "transport", "service_name": "gridcrew-api"}
    for replacement in ("secret", "task-body-marker"):
        replaced = labels.replace("gridcrew-api", replacement)
        assert parse_gridcrew_metrics(f"gridcrew_m2_observation_available{{{replaced}}} 1") == ()
