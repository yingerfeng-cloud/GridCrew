"""Prepared Agent start over the original Worker queues; no CLI selects this entry."""

from uuid import UUID

from gridcrew_application import InvalidMutation
from gridcrew_config import Settings
from gridcrew_contracts.model_calibration import CalibrationTaskRequest
from gridcrew_persistence.model_calibration_access import SqlCalibrationAccountAccess

from gridcrew_worker_agent.main import _run_worker
from gridcrew_worker_agent.model_calibration import CalibrationRuntime
from gridcrew_worker_agent.reference_startup import (
    ReferenceAgentStartupBindings,
    load_reference_agent_bindings,
)


async def prepared_reference_agent_worker(
    settings: Settings,
    *,
    enabled: bool = False,
    configured: ReferenceAgentStartupBindings | None = None,
) -> None:
    if enabled is not True:
        raise InvalidMutation("Prepared reference Worker is disabled")
    if configured is not None and not isinstance(configured, ReferenceAgentStartupBindings):
        raise InvalidMutation("Prepared Worker requires its original loaded bindings")
    if configured is None:
        configured = await load_reference_agent_bindings(settings, enabled=True)
    await _run_worker(
        settings,
        bindings=configured.cognition.controlled(),
        historical_counters=configured.historical_counters,
        reference_inputs=True,
    )


async def prepared_reference_account_access(
    configured: ReferenceAgentStartupBindings,
    runtime: CalibrationRuntime,
    *,
    enabled: bool = False,
) -> UUID:
    """Read an existing first receipt without sending or reloading credentials."""
    if enabled is not True:
        raise InvalidMutation("Prepared account access capture is disabled")
    if (
        runtime.inventory is not configured.cognition.inventory
        or len(runtime.plan.tasks) != 1
        or runtime.plan.tenant_id != runtime.inventory.tenant_id
    ):
        raise InvalidMutation("Prepared capture requires one original same-process target")
    return await SqlCalibrationAccountAccess(
        runtime.store, runtime.inventory, enabled=True
    ).capture(
        CalibrationTaskRequest(plan=runtime.plan, task=runtime.plan.tasks[0]),
        evaluation_workspaces=True,
    )
