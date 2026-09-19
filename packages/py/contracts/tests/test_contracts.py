from uuid import uuid4

import pytest
from gridcrew_contracts import ErrorBody, ErrorEnvelope, SmokeRequest
from pydantic import ValidationError


def test_error_envelope_uses_gridcrew_code() -> None:
    envelope = ErrorEnvelope(
        error=ErrorBody(
            code="GC-API-404",
            message="Not found",
            correlation_id="correlation",
            trace_id="trace",
        )
    )

    assert envelope.model_dump()["error"]["details"] == {}


def test_error_envelope_rejects_unscoped_code() -> None:
    with pytest.raises(ValidationError):
        ErrorBody(code="UNKNOWN", message="bad", correlation_id="c", trace_id="t")


def test_smoke_request_rejects_unbounded_retry_demo() -> None:
    with pytest.raises(ValidationError):
        SmokeRequest(request_id=uuid4(), fail_tool_attempts=6)
