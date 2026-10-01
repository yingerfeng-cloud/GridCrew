"""Assertions on real read-only M2 snapshots and the owned Collector output."""

from __future__ import annotations

import asyncio
import json
import os
import re
from collections.abc import Callable
from typing import Any
from uuid import uuid4

import httpx
from gridcrew_dispatcher.observation import ExecutionMetrics, ExecutionObserver, ExecutionSnapshot
from gridcrew_observability import parse_gridcrew_metrics
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.resources import Resource
from sqlalchemy.engine import make_url


async def owned_empty_observation_database(prefix: str) -> tuple[str, str, str]:
    """Only a fresh test-owned UUID DB; no post-migration privilege changes."""
    from tests.integration.test_m2_s6_migrations import CONTAINER, PROJECT, _docker, _sql
    from tests.integration.test_m2_task_delivery import _database_urls

    if prefix not in {
        "gridcrew_test_s6_comp_observe",
        "gridcrew_test_s6_quarantine",
        "gridcrew_test_s6_publisher",
        "gridcrew_test_s7_legacy",
        "gridcrew_test_s7_regression",
    }:
        raise ValueError("Unregistered owned observation fixture")
    migration_url, application_url = _database_urls()
    source = make_url(migration_url)
    inspected = json.loads(await _docker("inspect", CONTAINER))[0]
    binding = inspected["NetworkSettings"]["Ports"].get("5432/tcp", [])
    if (
        inspected["Name"] != "/" + CONTAINER
        or inspected["Config"]["Labels"].get("com.docker.compose.project") != PROJECT
        or inspected["Config"]["Labels"].get("com.docker.compose.service") != "postgres"
        or not inspected["State"]["Running"]
        or inspected["State"]["Paused"]
        or inspected["State"].get("Health", {}).get("Status") != "healthy"
        or source.host != "127.0.0.1"
        or len(binding) != 1
        or binding[0]["HostIp"] != "127.0.0.1"
        or int(binding[0]["HostPort"]) != source.port
    ):
        raise RuntimeError("Observation fixture refuses an unverified database service")
    database = prefix + "_" + uuid4().hex
    await _sql(f'CREATE DATABASE "{database}" OWNER gridcrew_migrator')
    await _sql(
        f'REVOKE CONNECT ON DATABASE "{database}" FROM PUBLIC; '
        f'GRANT CONNECT ON DATABASE "{database}" TO gridcrew, gridcrew_migrator'
    )
    # Identical to the approved pre-migration bootstrap; later REVOKEs win.
    await _docker(
        "exec",
        CONTAINER,
        "psql",
        "-U",
        "postgres",
        "-d",
        database,
        "-v",
        "ON_ERROR_STOP=1",
        "-c",
        "REVOKE CREATE ON SCHEMA public FROM PUBLIC; "
        "GRANT USAGE ON SCHEMA public TO gridcrew; "
        "ALTER DEFAULT PRIVILEGES FOR ROLE gridcrew_migrator IN SCHEMA public "
        "GRANT SELECT, INSERT, UPDATE ON TABLES TO gridcrew",
    )
    return (
        database,
        source.set(database=database).render_as_string(hide_password=False),
        make_url(application_url).set(database=database).render_as_string(hide_password=False),
    )


def point_value(snapshot: ExecutionSnapshot, name: str, **labels: str) -> float | None:
    return next(
        (
            point.value
            for point in snapshot.points
            if point.name == name and dict(point.labels) == labels
        ),
        None,
    )


async def read_snapshot(
    observer: ExecutionObserver,
    predicate: Callable[[ExecutionSnapshot], bool],
    *,
    attempts: int = 40,
) -> ExecutionSnapshot:
    for _ in range(attempts):
        snapshot = await observer.observe()
        if predicate(snapshot):
            return snapshot
        await asyncio.sleep(0.1)
    raise AssertionError("Actual native/SQL snapshot did not meet the observation gate")


async def export_snapshot(
    snapshot: ExecutionSnapshot,
    metrics: ExecutionMetrics,
    provider: MeterProvider,
    expected_name: str,
    expected_value: float,
    **expected_labels: str,
) -> dict[str, Any]:
    metrics.update(snapshot)
    assert await asyncio.to_thread(provider.force_flush, timeout_millis=5000)
    # The locked SDK's public Resource detector caches one actual process UUID.
    # Resolve that real resource, so another retained test process's zero point
    # cannot masquerade as this process's cleared alert.
    instance_id = Resource.create().attributes["service.instance.id"]
    assert isinstance(instance_id, str)
    async with httpx.AsyncClient(timeout=3, trust_env=False) as client:
        for _ in range(150):
            response = await client.get(os.environ["GRIDCREW_TEST_OTEL_METRICS_URL"])
            response.raise_for_status()
            assert len(response.content) <= 1024 * 1024
            owned_lines = "\n".join(
                line for line in response.text.splitlines() if f'instance="{instance_id}"' in line
            )
            samples = parse_gridcrew_metrics(owned_lines)
            matches = [
                sample
                for sample in samples
                if sample.name == expected_name
                and sample.labels == {**expected_labels, "service_name": "gridcrew-api"}
                and sample.value == expected_value
            ]
            if matches:
                m2_lines = [
                    line for line in response.text.splitlines() if line.startswith("gridcrew_m2_")
                ]
                # Body-free finite points, not per-Task/tenant/Run series.
                assert all(
                    not any(
                        field in line
                        for field in (
                            "task_id=",
                            "tenant_id=",
                            "run_id=",
                            "workflow_id=",
                            "command_id=",
                            "protected-body-marker",
                            "exception.message",
                            "exception.stacktrace",
                        )
                    )
                    for line in m2_lines
                )
                return {
                    "sample": expected_name,
                    "value": expected_value,
                    "labels": expected_labels,
                    "m2_sample_count": len(m2_lines),
                    "available": sorted(snapshot.available),
                }
            await asyncio.sleep(0.1)
    # Metadata only, never print a metrics response or execution payload.
    observed_names = sorted(
        {sample.name for sample in samples if sample.name.startswith("gridcrew_m2_")}
    )
    raw_label_names = sorted(
        {
            key
            for line in response.text.splitlines()
            if line.startswith("gridcrew_m2_")
            for key in re.findall(r"([a-zA-Z_][a-zA-Z0-9_]*)=", line)
        }
    )
    raise AssertionError(
        f"Expected actual metric {expected_name}; parsed names={observed_names}, "
        f"label names={raw_label_names}"
    )
