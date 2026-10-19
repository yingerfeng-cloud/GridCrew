"""Shared server-only synthetic target enrollment from a bounded private JSON file."""

from __future__ import annotations

import os
import stat
from pathlib import Path
from typing import Annotated

from gridcrew_application.connector_target_discovery import DiscoverableConnectorTargets
from gridcrew_application.connector_targets import ConnectorTarget, ConnectorTargetCatalog
from gridcrew_application.document_publications import PublicationTarget
from gridcrew_contracts.assembly import FrozenContract
from gridcrew_contracts.connector_environments import ProtectedPublicationTarget, ProtectedTarget
from gridcrew_contracts.json_values import decode_json
from gridcrew_domain.assembly import AssetScope
from pydantic import Field


class ConnectorTargetConfigurationError(ValueError):
    pass


class TargetManifest(FrozenContract):
    schema_version: Annotated[int, Field(strict=True, ge=1, le=1)] = 1
    targets: tuple[ProtectedTarget, ...] = Field(max_length=128)


def load_connector_targets(path: Path | None) -> ConnectorTargetCatalog:
    if path is None:
        return DiscoverableConnectorTargets(())
    if path.suffix != ".json":
        raise ConnectorTargetConfigurationError("Target manifest must be private JSON")
    descriptor = None
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or metadata.st_uid != os.getuid()
            or stat.S_IMODE(metadata.st_mode) != 0o600
            or metadata.st_size > 65536
        ):
            raise ConnectorTargetConfigurationError(
                "Target manifest must be owned, private and bounded"
            )
        raw = os.read(descriptor, 65537)
        manifest = TargetManifest.model_validate(decode_json(raw, max_bytes=65536))
        entries = tuple(
            (
                PublicationTarget
                if isinstance(item, ProtectedPublicationTarget)
                else ConnectorTarget
            )(
                item.target_key,
                AssetScope(
                    item.scope.tenant_id, item.scope.organization_id, item.scope.workspace_id
                ),
                item.endpoint_allowlist[0],
                item.credential_ref,
                item.request_timeout_seconds,
            )
            for item in manifest.targets
        )
        return DiscoverableConnectorTargets(entries)
    except (OSError, ValueError):
        raise ConnectorTargetConfigurationError(
            "Invalid or unavailable private target manifest"
        ) from None
    finally:
        if descriptor is not None:
            os.close(descriptor)
