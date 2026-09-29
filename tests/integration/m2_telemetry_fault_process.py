"""An owned real SDK process with the SAME product logging/export configuration."""

from __future__ import annotations

import asyncio
import os
import sys
from datetime import timedelta

from gridcrew_config import Environment, Settings
from gridcrew_observability import configure_observability
from gridcrew_temporal_workflows import DATA_CONVERTER
from gridcrew_temporal_workflows.runtime_logging import safe_temporal_runtime
from pydantic import SecretStr
from temporalio.client import Client
from temporalio.contrib.opentelemetry import TracingInterceptor
from temporalio.worker import Worker

from tests.integration.m2_telemetry_fault_workflow import (
    TelemetryFaultWorkflow,
    telemetry_fault_activity,
)


async def run() -> None:
    settings = Settings(
        env=Environment.TEST,
        database_url=SecretStr("postgresql+asyncpg://unused/unused"),
        s3_access_key=SecretStr("unused"),
        s3_secret_key=SecretStr("unused"),
        service_name="gridcrew-s6-fault-probe",
        otel_exporter_otlp_endpoint=os.environ["GRIDCREW_TEST_OTLP_ENDPOINT"],
    )
    observation = configure_observability(settings)
    try:
        if sys.argv[1] == "uncaught":
            raise RuntimeError(os.environ["GRIDCREW_OWNED_FAULT_MARKER"])
        client = await Client.connect(
            os.environ["GRIDCREW_TEST_TEMPORAL_ADDRESS"],
            namespace=sys.argv[1],
            runtime=safe_temporal_runtime(),
            data_converter=DATA_CONVERTER,
            interceptors=[
                TracingInterceptor(observation.tracer, always_create_workflow_spans=True)
            ],
        )
        async with Worker(
            client,
            task_queue=sys.argv[2],
            workflows=[TelemetryFaultWorkflow],
            activities=[telemetry_fault_activity],
            graceful_shutdown_timeout=timedelta(seconds=3),
        ):
            # This fixture uses an explicit normal stop, not the SDK-default
            # async context cancellation masquerading as a business outcome.
            import signal

            stop = asyncio.Event()
            loop = asyncio.get_running_loop()
            loop.add_signal_handler(signal.SIGTERM, stop.set)
            await stop.wait()
    finally:
        observation.shutdown()


if __name__ == "__main__":
    asyncio.run(run())
