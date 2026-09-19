"""Infrastructure lifecycle behind the API boundary."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Protocol

from gridcrew_config import Environment, Settings
from gridcrew_contracts import (
    DependencyName,
    DependencyStatus,
    ServiceStatus,
    SmokeRequest,
    SmokeWorkflowResult,
)
from gridcrew_object_store import ObjectStoreProbe, S3ObjectStore
from gridcrew_observability import ObservabilityRuntime, configure_observability, get_logger
from gridcrew_persistence import DatabaseProbe, create_database_engine
from temporalio.client import Client

from gridcrew_api.errors import GridCrewError

logger = get_logger(__name__)


class ApiRuntime(Protocol):
    observability: ObservabilityRuntime

    async def dependencies(self) -> Sequence[DependencyStatus]: ...

    async def execute_smoke(
        self, request: SmokeRequest, *, correlation_id: str, trace_id: str
    ) -> SmokeWorkflowResult: ...

    async def close(self) -> None: ...


class InfrastructureRuntime:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.observability = configure_observability(settings)
        self.engine = create_database_engine(settings)
        self.database_probe = DatabaseProbe(self.engine)
        self.object_store = S3ObjectStore(settings)
        self.object_store_probe = ObjectStoreProbe(self.object_store)
        self.temporal_client: Client | None = None

    async def initialize(self) -> None:
        if self.settings.env is not Environment.PRODUCTION:
            try:
                await asyncio.to_thread(self.object_store.ensure_bucket)
            except Exception as error:
                logger.warning(
                    "object_store_bucket_initialization_failed",
                    error_type=type(error).__name__,
                )
        await self._connect_temporal()

    async def _connect_temporal(self) -> None:
        api_key = (
            self.settings.temporal_api_key.get_secret_value()
            if self.settings.temporal_api_key
            else None
        )
        try:
            self.temporal_client = await asyncio.wait_for(
                Client.connect(
                    self.settings.temporal_address,
                    namespace=self.settings.temporal_namespace,
                    api_key=api_key,
                    tls=True if api_key else False,
                ),
                timeout=3,
            )
        except Exception:
            self.temporal_client = None

    async def dependencies(self) -> Sequence[DependencyStatus]:
        database_result, object_store_result = await asyncio.gather(
            self.database_probe.check(),
            asyncio.to_thread(self.object_store_probe.check),
        )
        temporal = await self._temporal_status()
        return [
            DependencyStatus(
                name=DependencyName.POSTGRESQL,
                status=ServiceStatus.OK if database_result.available else ServiceStatus.UNAVAILABLE,
                latency_ms=database_result.latency_ms,
                message=database_result.message,
            ),
            temporal,
            DependencyStatus(
                name=DependencyName.S3,
                status=(
                    ServiceStatus.OK if object_store_result.available else ServiceStatus.UNAVAILABLE
                ),
                latency_ms=object_store_result.latency_ms,
                message=object_store_result.message,
            ),
            DependencyStatus(
                name=DependencyName.OTEL,
                status=ServiceStatus.OK,
                message="OTLP exporter configured",
            ),
        ]

    async def _temporal_status(self) -> DependencyStatus:
        if self.temporal_client is None:
            await self._connect_temporal()
        if self.temporal_client is None:
            return DependencyStatus(
                name=DependencyName.TEMPORAL,
                status=ServiceStatus.UNAVAILABLE,
                message="connection failed",
            )
        try:
            await asyncio.wait_for(self.temporal_client.service_client.check_health(), timeout=3)
        except Exception:
            return DependencyStatus(
                name=DependencyName.TEMPORAL,
                status=ServiceStatus.UNAVAILABLE,
                message="health check failed",
            )
        return DependencyStatus(name=DependencyName.TEMPORAL, status=ServiceStatus.OK)

    async def execute_smoke(
        self, request: SmokeRequest, *, correlation_id: str, trace_id: str
    ) -> SmokeWorkflowResult:
        del request, correlation_id, trace_id
        raise GridCrewError(
            "GC-TEMPORAL-NOT-READY",
            "Temporal smoke workflow is not registered yet",
            status_code=503,
        )

    async def close(self) -> None:
        await self.engine.dispose()
        self.observability.shutdown()


async def create_runtime(settings: Settings) -> InfrastructureRuntime:
    runtime = InfrastructureRuntime(settings)
    await runtime.initialize()
    return runtime
