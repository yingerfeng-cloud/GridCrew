"""Controlled recovery of one tenant-bound Artifact upload operation."""

from __future__ import annotations

import argparse
import asyncio
from uuid import UUID, uuid4

from gridcrew_application import ArtifactReconciliationService
from gridcrew_config import load_settings
from gridcrew_object_store import S3ObjectStore
from gridcrew_observability import configure_observability, get_logger
from gridcrew_persistence import SqlArtifactStore, create_database_engine

logger = get_logger(__name__)


def parser() -> argparse.ArgumentParser:
    value = argparse.ArgumentParser(
        description="Reconcile one pending GridCrew Artifact upload with audit evidence."
    )
    value.add_argument("--tenant-id", type=UUID, required=True)
    value.add_argument("--principal-id", type=UUID, required=True)
    value.add_argument("--operation-id", type=UUID, required=True)
    value.add_argument("--reason", required=True)
    return value


async def reconcile(
    *, tenant_id: UUID, principal_id: UUID, operation_id: UUID, reason: str
) -> None:
    settings = load_settings()
    observability = configure_observability(settings)
    engine = create_database_engine(settings)
    invocation_id = uuid4()
    try:
        result = await ArtifactReconciliationService(
            SqlArtifactStore.from_engine(engine),
            S3ObjectStore(settings),
        ).reconcile(
            tenant_id=tenant_id,
            principal_id=principal_id,
            operation_id=operation_id,
            reason=reason,
            correlation_id=f"artifact-reconcile-{invocation_id}",
            trace_id=invocation_id.hex,
        )
        logger.info(
            "artifact_upload_reconciled",
            tenant_id=str(result.tenant_id),
            operation_id=str(result.operation_id),
            artifact_id=str(result.artifact_id),
            artifact_version=result.artifact_version,
            state=result.state,
        )
    finally:
        await engine.dispose()
        observability.shutdown()


def main() -> None:
    arguments = parser().parse_args()
    asyncio.run(
        reconcile(
            tenant_id=arguments.tenant_id,
            principal_id=arguments.principal_id,
            operation_id=arguments.operation_id,
            reason=arguments.reason,
        )
    )


if __name__ == "__main__":
    main()
