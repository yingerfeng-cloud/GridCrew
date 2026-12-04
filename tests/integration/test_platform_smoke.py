from __future__ import annotations

import os
from uuid import uuid4

import httpx
import pytest
from gridcrew_contracts import HealthResponse, SmokeWorkflowResult


def api_url() -> str:
    value = os.environ.get("GRIDCREW_INTEGRATION_API_URL")
    if not value:
        pytest.skip("GRIDCREW_INTEGRATION_API_URL is required for real integration tests")
    return value.rstrip("/")


def bearer_token() -> str:
    value = os.environ.get("GRIDCREW_INTEGRATION_BEARER_TOKEN")
    if not value:
        pytest.skip("GRIDCREW_INTEGRATION_BEARER_TOKEN is required for real integration tests")
    return value


def tenant_id() -> str:
    value = os.environ.get("GRIDCREW_INTEGRATION_TENANT_ID")
    if not value:
        pytest.skip("GRIDCREW_INTEGRATION_TENANT_ID is required for real integration tests")
    return value


@pytest.mark.integration
def test_real_api_temporal_postgresql_and_s3_path_is_idempotent() -> None:
    base_url = api_url()
    request_id = uuid4()
    correlation_id = f"integration-{request_id}"
    payload = {"request_id": str(request_id), "fail_tool_attempts": 1}
    authorization = {
        "Authorization": f"Bearer {bearer_token()}",
        "X-GridCrew-Tenant-ID": tenant_id(),
    }

    with httpx.Client(base_url=base_url, timeout=120) as client:
        health_response = client.get("/health/ready")
        health_response.raise_for_status()
        health = HealthResponse.model_validate(health_response.json())
        assert health.status.value == "ok"

        first_response = client.post(
            "/api/v1/system/smoke/temporal",
            json=payload,
            headers={**authorization, "X-Correlation-ID": correlation_id},
        )
        first_response.raise_for_status()
        first = SmokeWorkflowResult.model_validate(first_response.json())

        second_response = client.post(
            "/api/v1/system/smoke/temporal",
            json=payload,
            headers={**authorization, "X-Correlation-ID": correlation_id},
        )
        second_response.raise_for_status()
        second = SmokeWorkflowResult.model_validate(second_response.json())

    assert first.workflow_id == f"gridcrew-smoke-{request_id}"
    assert first.run_id == second.run_id
    assert first == second
    assert first.tool_activity_attempt == 2
    assert first.database_status == "ok"
    assert first.object_store_status == "ok"
    assert first.checksum_verified is True
    assert first.correlation_id == correlation_id
    assert len(first.trace_id) == 32
