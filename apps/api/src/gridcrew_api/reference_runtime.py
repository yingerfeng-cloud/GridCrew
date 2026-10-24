"""Prepared API composition; the registered app and configuration do not select it."""

from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_config import Settings

from gridcrew_api.runtime import InfrastructureRuntime


class PreparedReferenceInfrastructureRuntime(InfrastructureRuntime):
    def __init__(
        self,
        settings: Settings,
        *,
        historical_counters: HistoricalChatCounters | None = None,
        enabled: bool = False,
    ) -> None:
        if enabled is not True:
            raise InvalidMutation("Prepared reference API is disabled")
        if settings.runtime_profile != "m3":
            raise InvalidMutation("Prepared reference API requires the M3 runtime")
        self._configure(settings, historical_counters=historical_counters, usage_based=True)


async def create_prepared_reference_runtime(
    settings: Settings,
    *,
    historical_counters: HistoricalChatCounters | None = None,
    enabled: bool = False,
) -> PreparedReferenceInfrastructureRuntime:
    runtime = PreparedReferenceInfrastructureRuntime(
        settings, historical_counters=historical_counters, enabled=enabled
    )
    try:
        await runtime.initialize()
    except BaseException:
        await runtime.close()
        raise
    return runtime
