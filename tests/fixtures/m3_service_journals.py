"""Actual diagnostic authorization/Registry/environment services over explicit stores."""

from dataclasses import replace
from uuid import uuid4

from gridcrew_application import (
    AuthorizationSnapshot,
    AuthorizationSubject,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.connector_target_discovery import DiscoverableConnectorTargets
from gridcrew_application.connector_targets import ConnectorTarget
from gridcrew_contracts.assembly import DependencyContract
from gridcrew_contracts.connector_environments import CreateConnectorEnvironmentRequest
from gridcrew_contracts.document_connector import DocumentReadInput, DocumentReadOutput
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_contracts.service_journals import JournalDiagnosticRequest, JournalPageInput
from gridcrew_domain.assembly import AssetScope, AssetVersionReference, payload_checksum
from gridcrew_domain.registry import RegistryDefinition, RegistryVersion, canonical_object
from gridcrew_tool_gateway.document_connector import ConnectorReadPermit, document_connector_binding
from gridcrew_tool_gateway.registry_diagnostic_authority import RegistryDiagnosticAuthority
from gridcrew_tool_gateway.service_journals import ReadOnlyJournalGateway

from tests.fixtures.m3_publication_environments import PublicationEnvironmentFixture


class FixtureCredentials:
    calls = 0

    async def resolve(self, permit: ConnectorReadPermit) -> str:
        self.calls += 1
        assert permit.target.credential_ref == "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN"
        return "fixture-only"


class JournalCase:
    def __init__(self, scope: AssetScope | None = None) -> None:
        self.f = PublicationEnvironmentFixture()
        f = self.f
        if scope is not None:
            f.scope = scope
            assert scope.organization_id is not None
            f.actor = replace(
                f.actor,
                tenant_id=scope.tenant_id,
                organization_scope=frozenset({scope.organization_id}),
                workspace_scope=frozenset({scope.workspace_id})
                if scope.workspace_id is not None
                else frozenset(),
            )
            f.subject = replace(f.subject, tenant_id=scope.tenant_id)
        self.allow()
        self.credentials = FixtureCredentials()

    def allow(self, scope_type: ScopeType = ScopeType.WORKSPACE) -> None:
        f = self.f
        actions = ("connector:read", "connector:manage", "connector:test")
        f.snapshot = AuthorizationSnapshot(
            f.actor,
            (
                PolicyGrant(
                    uuid4(),
                    1,
                    "allow",
                    actions,
                    {},
                    1,
                    policy_checksum(effect="allow", actions=actions, conditions={}),
                    scope_type,
                    organization_scope=f.actor.organization_scope,
                    workspace_scope=f.actor.workspace_scope,
                ),
            ),
        )

    async def bind(
        self, origin: str, *, limit: int = 128, target_scope: AssetScope | None = None
    ) -> "JournalCase":
        f = self.f
        binding = document_connector_binding()
        definition = RegistryDefinition(
            "Synthetic document diagnostics",
            canonical_object(DocumentReadInput.model_json_schema()),
            canonical_object(DocumentReadOutput.model_json_schema()),
            binding,
            canonical_object(
                RegistryGovernance(
                    summary="Owned journal diagnostic", maximum_autonomy="L0", risk_level="low"
                ).model_dump(mode="json")
            ),
        )
        parent = replace(
            f.registry_rows.parent,
            tenant_id=f.scope.tenant_id,
            organization_id=f.scope.organization_id,
            workspace_id=f.scope.workspace_id,
            owner_principal_id=f.actor.principal_id,
        )
        payload = {
            "kind": "connector",
            "scope": f.scope.to_payload(),
            "object_id": str(parent.id),
            "version": 1,
            "definition": definition.to_payload(),
        }
        version = RegistryVersion(
            AssetVersionReference(parent.kind, f.scope, parent.id, 1, payload_checksum(payload)),
            definition,
        )
        f.registry_rows.parent, f.registry_rows.version = parent, version
        f.connector = DependencyContract.model_validate(version.descriptor().to_payload())
        self.target = ConnectorTarget(
            "journal.source.v1",
            target_scope or f.scope,
            origin,
            "env:GRIDCREW_M3_SYNTHETIC_DOCUMENTS_TOKEN",
        )
        f.service._targets = DiscoverableConnectorTargets((self.target,))
        body = f.body()
        body["target_key"] = self.target.target_key
        body["metadata"]["workspace_id"] = (
            str(f.scope.workspace_id) if f.scope.workspace_id is not None else None
        )
        env = await f.service.create_environment(
            f.subject,
            CreateConnectorEnvironmentRequest.model_validate(body),
            idempotency_key="journal.environment",
        )
        self.request = JournalDiagnosticRequest(
            connector=f.connector.reference,
            environment=env.reference,
            input=JournalPageInput(request_key="owned.journal", limit=limit),
        )
        self.authority = RegistryDiagnosticAuthority(
            f.service._authorization, f.registry, f.service
        )
        self.gateway = ReadOnlyJournalGateway(self.authority, self.credentials)
        return self

    @property
    def subject(self) -> AuthorizationSubject:
        return self.f.subject
