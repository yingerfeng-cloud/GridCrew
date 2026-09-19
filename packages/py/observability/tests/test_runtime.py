from gridcrew_observability import bind_context, clear_context, current_trace_id


def test_trace_id_uses_fallback_without_active_span() -> None:
    assert current_trace_id("fallback") == "fallback"


def test_log_context_can_be_bound_and_cleared() -> None:
    bind_context(correlation_id="correlation")
    clear_context()
