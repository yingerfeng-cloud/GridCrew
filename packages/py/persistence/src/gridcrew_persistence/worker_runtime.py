"""Read-only startup assets and existing service identities for the three M3 roles.

This is composition, not account validation or permission assignment. Local assets
are checked before opening SQL. The short-lived resolver engine is always closed;
the actual Worker rechecks its collectors before connecting to Temporal/storage.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from uuid import UUID

from gridcrew_application import AuthorizationSubject
from gridcrew_application.evaluation_input_rechecks import HistoricalChatCounters
from gridcrew_application.model_counter_assets import LoadedChatCounters, load_chat_counter_assets
from gridcrew_application.model_messages import ModelMessageTokenCounter, UnavailableLegacyCounter
from gridcrew_config import Settings
from gridcrew_config.worker_collectors import (
    CollectorPurpose,
    WorkerCollectorManifest,
    load_worker_collectors,
)
from gridcrew_config.worker_runtime import (
    ReferenceWorkerRuntimeManifest,
    WorkerRole,
    WorkerRuntimeConfigurationError,
    WorkerRuntimeManifest,
    load_reference_worker_runtime,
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


@dataclass(frozen=True, slots=True, repr=False)
class ReferenceWorkerRuntimeAssets:
    manifest: ReferenceWorkerRuntimeManifest
    collectors: WorkerCollectorManifest
    purposes: tuple[CollectorPurpose, ...]
    counters: LoadedChatCounters | None

    @property
    def current_counter(self) -> ModelMessageTokenCounter:
        return self.counters.current if self.counters is not None else UnavailableLegacyCounter()

    @property
    def historical_counters(self) -> HistoricalChatCounters:
        return self.counters.historical if self.counters is not None else HistoricalChatCounters(())


def load_worker_runtime_assets(settings: Settings, role: WorkerRole) -> WorkerRuntimeAssets:
    if settings.runtime_profile != "m3":
        raise WorkerRuntimeConfigurationError("Explicit M3 runtime profile is required")
    manifest = load_worker_runtime(settings.worker_runtime_path, expected_role=role)
    collectors, purposes = _collector_references(settings, role, manifest.tenant_id)
    counters = load_chat_counter_assets(
        manifest.metering_assets.directory, manifest.metering_assets.checksum
    )
    return WorkerRuntimeAssets(manifest, collectors, purposes, counters)


def load_reference_worker_runtime_assets(
    settings: Settings, role: WorkerRole, *, enabled: bool = False
) -> ReferenceWorkerRuntimeAssets:
    if enabled is not True:
        raise WorkerRuntimeConfigurationError("Usage-based worker runtime is disabled")
    if settings.runtime_profile != "m3":
        raise WorkerRuntimeConfigurationError("Explicit M3 runtime profile is required")
    manifest = load_reference_worker_runtime(
        settings.worker_runtime_path, expected_role=role, enabled=True
    )
    collectors, purposes = _collector_references(settings, role, manifest.tenant_id)
    counters = (
        load_chat_counter_assets(
            manifest.metering_assets.directory, manifest.metering_assets.checksum
        )
        if manifest.metering_assets is not None
        else None
    )
    return ReferenceWorkerRuntimeAssets(manifest, collectors, purposes, counters)


def _collector_references(
    settings: Settings, role: WorkerRole, tenant: UUID
) -> tuple[WorkerCollectorManifest, tuple[CollectorPurpose, ...]]:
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
        collectors.require(tenant, purpose)
    if settings.connector_target_manifest_path is None:
        raise WorkerRuntimeConfigurationError("M3 connector target references are required")
    return collectors, purposes


async def resolve_runtime_collectors(
    settings: Settings, assets: WorkerRuntimeAssets | ReferenceWorkerRuntimeAssets
) -> Mapping[CollectorPurpose, AuthorizationSubject]:
    engine = create_database_engine(settings)
    try:
        return await resolve_worker_collectors(
            engine, assets.collectors, assets.manifest.tenant_id, assets.purposes
        )
    finally:
        await engine.dispose()
