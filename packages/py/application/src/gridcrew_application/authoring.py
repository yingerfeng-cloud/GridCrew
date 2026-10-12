"""Scoped metadata shared by independent versioned domain objects."""

from dataclasses import dataclass
from uuid import UUID

from gridcrew_domain.assembly import AssetKind, AssetScope


@dataclass(frozen=True, slots=True)
class VersionedObjectRecord:
    kind: AssetKind
    id: UUID
    tenant_id: UUID
    organization_id: UUID | None
    workspace_id: UUID | None
    owner_principal_id: UUID
    business_key: str
    name: str
    status: str
    revision: int
    current_version: int | None

    @property
    def scope(self) -> AssetScope:
        return AssetScope(self.tenant_id, self.organization_id, self.workspace_id)
