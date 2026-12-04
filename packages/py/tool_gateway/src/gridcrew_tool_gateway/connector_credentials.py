"""Send-time synthetic credentials for exact server-enrolled connector targets.

No dotenv, model key, network, implicit target enrollment or IAM grant. The
Gateway must obtain current authorization before passing its private permit.
"""

import os
import re

from gridcrew_application.connector_targets import ConnectorTargetCatalog
from gridcrew_application.registry_resolution import scope_allows
from gridcrew_domain.assembly import AssetKind

from gridcrew_tool_gateway.document_connector import ConnectorReadError, ConnectorReadPermit


class SyntheticConnectorCredentials:
    def __init__(self, targets: ConnectorTargetCatalog) -> None:
        self._targets = targets

    async def resolve(self, permit: ConnectorReadPermit) -> str | None:
        target = permit.target
        scope = permit.environment.scope
        enrolled = self._targets.get(scope, target.target_key)
        if (
            target.credential_ref not in (None, "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN")
            or permit.environment.kind is not AssetKind.CONNECTOR_ENVIRONMENT
            or permit.connector.reference.kind is not AssetKind.CONNECTOR
            or permit.context.tenant_id != scope.tenant_id
            or enrolled is None
            or type(enrolled) is not type(target)
            or enrolled.payload() != target.payload()
            or not scope_allows(scope, target.scope)
            or not scope_allows(scope, permit.connector.reference.scope)
            or permit.connector.binding_id != target.payload()["binding_id"]
        ):
            raise ConnectorReadError("credential_target_mismatch")
        if target.credential_ref is None:
            return None
        # Resolve afresh after admission. Removing/rotating the process credential
        # affects the next request; never cache a secret in a target or receipt.
        credential = os.environ.get("GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN")
        if (
            not credential
            or len(credential) > 8192
            or re.fullmatch(r"[A-Za-z0-9._~+/-]+=*", credential) is None
        ):
            raise ConnectorReadError("credential_unavailable")
        return credential
