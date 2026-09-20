"""Identity and tenancy domain values with no framework dependencies."""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum
from urllib.parse import SplitResult, urlsplit, urlunsplit
from uuid import UUID


class ActorType(StrEnum):
    HUMAN = "human"
    SERVICE = "service"
    DIGITAL_EMPLOYEE = "digital_employee"
    SYSTEM = "system"


class LifecycleStatus(StrEnum):
    ACTIVE = "active"
    DISABLED = "disabled"


class ConcurrentModification(ValueError):
    """Raised when a caller mutates an aggregate from a stale version."""


def _require_real_uuid(value: UUID, field_name: str) -> None:
    if value.int == 0:
        raise ValueError(f"{field_name} must not be the nil UUID")


def _require_version(value: int) -> None:
    if value < 1:
        raise ValueError("version must be at least 1")


def _require_business_key(value: str) -> None:
    if not value or value != value.strip() or len(value) > 128:
        raise ValueError("business_key must be a trimmed value of at most 128 characters")


def normalize_issuer(value: str) -> str:
    """Canonicalize an OIDC issuer without weakening path or scheme checks."""

    parsed = urlsplit(value)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname:
        raise ValueError("issuer must be an absolute HTTP(S) URL")
    if parsed.query or parsed.fragment or parsed.username or parsed.password:
        raise ValueError("issuer must not contain credentials, query, or fragment")

    hostname = parsed.hostname.lower()
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    port = parsed.port
    if port is not None and not (
        (parsed.scheme.lower() == "https" and port == 443)
        or (parsed.scheme.lower() == "http" and port == 80)
    ):
        hostname = f"{hostname}:{port}"
    path = parsed.path.rstrip("/")
    canonical = SplitResult(parsed.scheme.lower(), hostname, path, "", "")
    return urlunsplit(canonical)


@dataclass(frozen=True, slots=True)
class TenantScope:
    tenant_id: UUID

    def __post_init__(self) -> None:
        _require_real_uuid(self.tenant_id, "tenant_id")


@dataclass(frozen=True, slots=True)
class VersionedReference:
    object_id: UUID
    version: int

    def __post_init__(self) -> None:
        _require_real_uuid(self.object_id, "object_id")
        _require_version(self.version)


@dataclass(frozen=True, slots=True)
class Principal:
    id: UUID
    actor_type: ActorType
    display_name: str
    status: LifecycleStatus = LifecycleStatus.ACTIVE
    version: int = 1

    def __post_init__(self) -> None:
        _require_real_uuid(self.id, "principal_id")
        _require_version(self.version)
        if not self.display_name.strip():
            raise ValueError("display_name must not be blank")


@dataclass(frozen=True, slots=True)
class ExternalIdentity:
    id: UUID
    issuer: str
    subject: str
    principal_id: UUID

    def __post_init__(self) -> None:
        _require_real_uuid(self.id, "external_identity_id")
        _require_real_uuid(self.principal_id, "principal_id")
        if not self.subject.strip():
            raise ValueError("subject must not be blank")
        object.__setattr__(self, "issuer", normalize_issuer(self.issuer))


@dataclass(frozen=True, slots=True)
class Tenant:
    id: UUID
    business_key: str
    name: str
    status: LifecycleStatus = LifecycleStatus.ACTIVE
    version: int = 1

    def __post_init__(self) -> None:
        _require_real_uuid(self.id, "tenant_id")
        _require_business_key(self.business_key)
        _require_version(self.version)
        if not self.name.strip():
            raise ValueError("tenant name must not be blank")

    def rename(self, name: str, *, expected_version: int) -> Tenant:
        if expected_version != self.version:
            raise ConcurrentModification("tenant version does not match")
        if not name.strip():
            raise ValueError("tenant name must not be blank")
        return replace(self, name=name, version=self.version + 1)


@dataclass(frozen=True, slots=True)
class TenantMembership:
    id: UUID
    tenant_id: UUID
    principal_id: UUID
    status: LifecycleStatus = LifecycleStatus.ACTIVE
    version: int = 1

    def __post_init__(self) -> None:
        _require_real_uuid(self.id, "membership_id")
        TenantScope(self.tenant_id)
        _require_real_uuid(self.principal_id, "principal_id")
        _require_version(self.version)


@dataclass(frozen=True, slots=True)
class Organization:
    id: UUID
    tenant_id: UUID
    business_key: str
    name: str
    parent_id: UUID | None = None
    status: LifecycleStatus = LifecycleStatus.ACTIVE
    version: int = 1

    def __post_init__(self) -> None:
        _require_real_uuid(self.id, "organization_id")
        TenantScope(self.tenant_id)
        _require_business_key(self.business_key)
        _require_version(self.version)
        if self.parent_id == self.id:
            raise ValueError("organization cannot be its own parent")
        if not self.name.strip():
            raise ValueError("organization name must not be blank")


@dataclass(frozen=True, slots=True)
class Workspace:
    id: UUID
    tenant_id: UUID
    organization_id: UUID
    business_key: str
    name: str
    status: LifecycleStatus = LifecycleStatus.ACTIVE
    version: int = 1

    def __post_init__(self) -> None:
        _require_real_uuid(self.id, "workspace_id")
        TenantScope(self.tenant_id)
        _require_real_uuid(self.organization_id, "organization_id")
        _require_business_key(self.business_key)
        _require_version(self.version)
        if not self.name.strip():
            raise ValueError("workspace name must not be blank")
