from gridcrew_observability import (
    bind_context,
    clear_context,
    create_noop_observability,
    current_trace_id,
)


def test_trace_id_uses_fallback_without_active_span() -> None:
    assert current_trace_id("fallback") == "fallback"


def test_log_context_can_be_bound_and_cleared() -> None:
    bind_context(correlation_id="correlation")
    clear_context()


def test_runtime_exposes_service_and_request_metric_instruments() -> None:
    runtime = create_noop_observability()

    assert runtime.service_start_counter is not None
    assert runtime.request_counter is not None
    assert runtime.request_duration_ms is not None
    assert runtime.authorization_counter is not None
    assert runtime.artifact_operation_counter is not None
    assert runtime.artifact_operation_duration_ms is not None
