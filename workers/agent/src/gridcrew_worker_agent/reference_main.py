"""Prepared Agent start over the original Worker queues; no CLI selects this entry."""

from gridcrew_application import InvalidMutation
from gridcrew_config import Settings

from gridcrew_worker_agent.main import _run_worker
from gridcrew_worker_agent.reference_startup import load_reference_agent_bindings


async def prepared_reference_agent_worker(settings: Settings, *, enabled: bool = False) -> None:
    if enabled is not True:
        raise InvalidMutation("Prepared reference Worker is disabled")
    configured = await load_reference_agent_bindings(settings, enabled=True)
    await _run_worker(
        settings,
        bindings=configured.cognition.controlled(),
        historical_counters=configured.historical_counters,
        reference_inputs=True,
    )
