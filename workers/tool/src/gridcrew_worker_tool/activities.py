"""Tool Worker activities for the M0 platform smoke path."""

from __future__ import annotations

from gridcrew_contracts import ToolProbeInput, ToolProbeResult
from gridcrew_observability import bind_context, clear_context, get_logger
from gridcrew_persistence import DatabaseProbe
from gridcrew_temporal_workflows import TOOL_ACTIVITY_NAME
from temporalio import activity
from temporalio.exceptions import ApplicationError

logger = get_logger(__name__)


class ToolActivities:
    def __init__(self, database_probe: DatabaseProbe, service_name: str) -> None:
        self._database_probe = database_probe
        self._service_name = service_name

    @activity.defn(name=TOOL_ACTIVITY_NAME)
    async def probe_postgresql(self, request: ToolProbeInput) -> ToolProbeResult:
        info = activity.info()
        bind_context(correlation_id=request.correlation_id, trace_id=request.trace_id)
        try:
            activity.heartbeat({"phase": "postgresql-probe", "attempt": info.attempt})
            if info.attempt <= request.fail_attempts:
                logger.warning("smoke_tool_retry_demonstration", attempt=info.attempt)
                raise ApplicationError(
                    "Configured M0 retry demonstration",
                    type="GridCrewRetryableProbeError",
                    non_retryable=False,
                )
            result = await self._database_probe.check()
            if not result.available:
                raise ApplicationError(
                    "PostgreSQL probe failed",
                    type="GridCrewDatabaseUnavailable",
                    non_retryable=False,
                )
            logger.info("smoke_tool_probe_completed", attempt=info.attempt)
            return ToolProbeResult(
                attempt=info.attempt,
                database_status="ok",
                worker_service_name=self._service_name,
                correlation_id=request.correlation_id,
                trace_id=request.trace_id,
            )
        finally:
            clear_context()
