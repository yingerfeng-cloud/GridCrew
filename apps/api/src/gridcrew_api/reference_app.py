"""Prepared app over all original routes and the same managed runtime lifespan."""

from functools import partial

from fastapi import FastAPI
from gridcrew_application import InvalidMutation
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_config import Settings

from gridcrew_api.app import _create_app
from gridcrew_api.reference_runtime import create_prepared_reference_runtime


def prepared_reference_app(
    settings: Settings,
    *,
    historical_counters: HistoricalChatCounters | None = None,
    enabled: bool = False,
) -> FastAPI:
    if enabled is not True:
        raise InvalidMutation("Prepared reference API is disabled")
    if settings.runtime_profile != "m3":
        raise InvalidMutation("Prepared reference API requires the M3 runtime")
    return _create_app(
        settings,
        historical_counters=historical_counters,
        runtime_factory=partial(create_prepared_reference_runtime, enabled=True),
    )
