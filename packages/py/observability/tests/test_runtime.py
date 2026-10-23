import logging
import sys

import pytest
import structlog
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


def test_http_client_logs_never_use_configured_debug_level(monkeypatch: pytest.MonkeyPatch) -> None:
    from gridcrew_observability.runtime import _configure_logging

    previous = {name: logging.getLogger(name).level for name in ("httpx", "httpx2", "httpcore")}
    previous_formatters = [
        (handler, handler.formatter)
        for name in (None, "uvicorn", "uvicorn.error", "uvicorn.access")
        for handler in logging.getLogger(name).handlers
    ]
    previous_hook = sys.excepthook
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: None)
    monkeypatch.setattr(structlog, "configure", lambda **kwargs: None)
    try:
        _configure_logging("DEBUG")
        assert all(logging.getLogger(name).level == logging.WARNING for name in previous)
    finally:
        sys.excepthook = previous_hook
        for handler, formatter in previous_formatters:
            handler.setFormatter(formatter)
        for name, level in previous.items():
            logging.getLogger(name).setLevel(level)
