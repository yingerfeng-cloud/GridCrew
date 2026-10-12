"""Trusted synthetic target values and catalogs; no network or credential resolution."""

from __future__ import annotations

from dataclasses import dataclass
from types import MappingProxyType
from urllib.parse import urlsplit

from gridcrew_domain.assembly import AssetScope, payload_checksum, require_key

DOCUMENT_CONNECTOR_BINDING = "gridcrew.m3.synthetic.documents.connector.v1"
DOCUMENT_PROTOCOL_PROFILE = "gridcrew.synthetic.documents.http.v1"


@dataclass(frozen=True, slots=True)
class ConnectorTarget:
    target_key: str
    scope: AssetScope
    origin: str
    credential_ref: str | None = None
    request_timeout_seconds: int = 30

    def __post_init__(self) -> None:
        require_key(self.target_key, "target_key")
        # This first platform profile is for independently running synthetic acceptance services.
        # A customer/private-network profile must have its own reviewed egress implementation.
        parsed = urlsplit(self.origin)
        try:
            valid_port = parsed.port is not None and 1024 <= parsed.port <= 65535
        except ValueError as error:
            raise ValueError("invalid synthetic target origin") from error
        if (
            parsed.scheme != "http"
            or parsed.hostname != "127.0.0.1"
            or not valid_port
            or parsed.username is not None
            or parsed.password is not None
            or parsed.path
            or parsed.query
            or parsed.fragment
            or self.origin != f"http://127.0.0.1:{parsed.port}"
        ):
            raise ValueError("synthetic target requires a canonical explicit loopback origin")
        if self.credential_ref not in (None, "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN"):
            raise ValueError("credential reference is outside this synthetic connector profile")
        if (
            type(self.request_timeout_seconds) is not int
            or not 1 <= self.request_timeout_seconds <= 60
        ):
            raise ValueError("synthetic target deadline must be an integer between 1 and 60")

    @property
    def checksum(self) -> str:
        return payload_checksum(self.payload())

    def payload(self) -> dict[str, object]:
        return {
            "target_key": self.target_key,
            "scope": self.scope.to_payload(),
            "protocol_profile": DOCUMENT_PROTOCOL_PROFILE,
            "binding_id": DOCUMENT_CONNECTOR_BINDING,
            "endpoint_allowlist": [self.origin],
            "credential_ref": self.credential_ref,
            "request_timeout_seconds": self.request_timeout_seconds,
        }


class ConnectorTargetCatalog:
    def __init__(self, entries: tuple[ConnectorTarget, ...]) -> None:
        by_key = {(entry.scope.tenant_id, entry.target_key): entry for entry in entries}
        if len(by_key) != len(entries):
            raise ValueError("duplicate tenant connector target key")
        self._entries = MappingProxyType(by_key)

    def get(self, scope: AssetScope, target_key: str) -> ConnectorTarget | None:
        entry = self._entries.get((scope.tenant_id, target_key))
        if entry is None:
            return None
        if entry.scope.organization_id not in (
            None,
            scope.organization_id,
        ) or entry.scope.workspace_id not in (None, scope.workspace_id):
            return None
        return entry
