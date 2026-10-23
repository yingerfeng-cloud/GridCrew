"""Read-only startup assets and existing service identities for the three M3 roles.

This is composition, not account validation or permission assignment. Local assets
are checked before opening SQL. The short-lived resolver engine is always closed;
the actual Worker rechecks its collectors before connecting to Temporal/storage.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from gridcrew_application import AuthorizationSubject
from gridcrew_application.model_counter_assets import LoadedChatCounters, load_chat_counter_assets
from gridcrew_config import Settings
from gridcrew_config.worker_collectors import (
    CollectorPurpose,
    WorkerCollectorManifest,
    load_worker_collectors,
)
from gridcrew_config.worker_runtime import (
    WorkerRole,
    WorkerRuntimeConfigurationError,
    WorkerRuntimeManifest,
    load_worker_runtime,
)

from gridcrew_persistence import create_database_engine
from gridcrew_persistence.worker_collectors import resolve_worker_collectors


@dataclass(frozen=True, slots=True, repr=False)
class WorkerRuntimeAssets:
    manifest: WorkerRuntimeManifest
    collectors: WorkerCollectorManifest
    purposes: tuple[CollectorPurpose, ...]
    counters: LoadedChatCounters


def load_worker_runtime_assets(settings: Settings, role: WorkerRole) -> WorkerRuntimeAssets:
    if settings.runtime_profile != "m3":
        raise WorkerRuntimeConfigurationError("Explicit M3 runtime profile is required")
    manifest = load_worker_runtime(settings.worker_runtime_path, expected_role=role)
    collectors = load_worker_collectors(settings.worker_collectors_path)
    if collectors is None:
        raise WorkerRuntimeConfigurationError("M3 worker collector references are required")
    purpose_map: dict[WorkerRole, tuple[CollectorPurpose, ...]] = {
        "agent": ("model",),
        "tool": ("model", "capability"),
        "artifact": ("model", "capability", "delivery"),
    }
    purposes = purpose_map[role]
    for purpose in purposes:
        collectors.require(manifest.tenant_id, purpose)
    if settings.connector_target_manifest_path is None:
        raise WorkerRuntimeConfigurationError("M3 connector target references are required")
    counters = load_chat_counter_assets(
        manifest.metering_assets.directory, manifest.metering_assets.checksum
    )
    return WorkerRuntimeAssets(manifest, collectors, purposes, counters)


async def resolve_runtime_collectors(
    settings: Settings, assets: WorkerRuntimeAssets
) -> Mapping[CollectorPurpose, AuthorizationSubject]:
    engine = create_database_engine(settings)
    try:
        return await resolve_worker_collectors(
            engine, assets.collectors, assets.manifest.tenant_id, assets.purposes
        )
    finally:
        await engine.dispose()
