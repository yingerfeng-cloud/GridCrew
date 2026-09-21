from __future__ import annotations

import asyncio
import os
import subprocess
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

SENSITIVE_TABLE_QUERIES = (
    text("SELECT count(*) FROM audit_events AS value WHERE row_to_json(value)::text LIKE :marker"),
    text(
        "SELECT count(*) FROM security_audit_events AS value "
        "WHERE row_to_json(value)::text LIKE :marker"
    ),
    text("SELECT count(*) FROM outbox_events AS value WHERE row_to_json(value)::text LIKE :marker"),
    text("SELECT count(*) FROM evidence AS value WHERE row_to_json(value)::text LIKE :marker"),
)


def _environment() -> tuple[str, str, str, str, str]:
    values = tuple(
        os.environ.get(name)
        for name in (
            "GRIDCREW_INTEGRATION_API_URL",
            "GRIDCREW_TEST_OTEL_METRICS_URL",
            "GRIDCREW_TEST_JAEGER_URL",
            "GRIDCREW_TEST_APP_DATABASE_URL",
            "GRIDCREW_INTEGRATION_API_CONTAINER",
        )
    )
    if any(value is None for value in values):
        pytest.skip("real API, Collector, Jaeger, database, and API container are required")
    api_url, metrics_url, jaeger_url, database_url, container = values
    assert api_url and metrics_url and jaeger_url and database_url and container
    return (
        api_url.rstrip("/"),
        metrics_url,
        jaeger_url.rstrip("/"),
        database_url,
        container,
    )


async def _wait_for_metrics(metrics_url: str) -> str:
    async with httpx.AsyncClient(timeout=10) as client:
        for _ in range(30):
            response = await client.get(metrics_url)
            response.raise_for_status()
            payload = response.text
            if all(
                name in payload
                for name in (
                    "gridcrew_http_server_requests_total",
                    "gridcrew_authorization_decisions_total",
                    "gridcrew_artifact_operations_total",
                )
            ):
                return payload
            await asyncio.sleep(2)
    pytest.fail("GridCrew metrics were not exported within 60 seconds")


async def _wait_for_trace(jaeger_url: str, trace_id: str) -> str:
    async with httpx.AsyncClient(timeout=10) as client:
        for _ in range(20):
            response = await client.get(f"{jaeger_url}/api/traces/{trace_id}")
            if response.status_code == 200 and trace_id in response.text:
                return response.text
            await asyncio.sleep(1)
    pytest.fail("the rejected request trace was not queryable in Jaeger")


@pytest.mark.integration
async def test_real_metrics_trace_and_sensitive_value_boundaries() -> None:
    api_url, metrics_url, jaeger_url, database_url, api_container = _environment()
    marker = f"m1-sensitive-{uuid4().hex}"
    tenant_id = str(uuid4())
    headers = {
        "Authorization": f"Bearer {marker}",
        "X-GridCrew-Tenant-ID": tenant_id,
        "X-Correlation-ID": f"observability-{uuid4()}",
    }
    async with httpx.AsyncClient(base_url=api_url, timeout=20) as client:
        denied = await client.get("/api/v1/artifacts", headers=headers)
        assert denied.status_code == 401
        upload_denied = await client.post(
            f"/api/v1/artifacts/{uuid4()}/versions",
            headers=headers,
            files={"file": (f"{marker}.json", f'{{"secret":"{marker}"}}', "application/json")},
        )
        assert upload_denied.status_code == 401
    trace_id = upload_denied.headers["X-Trace-ID"]

    metrics_payload, trace_payload = await asyncio.gather(
        _wait_for_metrics(metrics_url), _wait_for_trace(jaeger_url, trace_id)
    )
    assert 'result="denied"' in metrics_payload
    assert 'operation="upload"' in metrics_payload
    assert marker not in metrics_payload
    assert marker not in trace_payload

    engine = create_async_engine(database_url)
    try:
        async with engine.connect() as connection:
            for query in SENSITIVE_TABLE_QUERIES:
                matches = await connection.scalar(
                    query,
                    {"marker": f"%{marker}%"},
                )
                assert matches == 0
    finally:
        await engine.dispose()

    completed = await asyncio.to_thread(
        subprocess.run,
        ["docker", "logs", api_container],
        check=False,
        capture_output=True,
        text=True,
    )
    assert completed.returncode == 0
    assert marker not in completed.stdout
    assert marker not in completed.stderr
    await asyncio.to_thread(_assert_marker_absent_from_web_build, marker)


def _assert_marker_absent_from_web_build(marker: str) -> None:
    web_dist = Path(__file__).resolve().parents[2] / "apps/web/dist"
    if web_dist.is_dir():
        for file_path in web_dist.rglob("*"):
            if file_path.is_file():
                assert marker.encode() not in file_path.read_bytes()
