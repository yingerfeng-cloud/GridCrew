"""Current scope/authorization composition with explicit ports; no database or worker claim."""

from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthenticationMethod,
    AuthorizationDenied,
    AuthorizationSubject,
    ResourceNotFound,
)
from gridcrew_application.authorization import AuthorizationDecision, AuthorizationRequest
from gridcrew_application.policy import AuthorizationService
from gridcrew_application.registry import RegistryService, RegistryStore
from gridcrew_application.registry_resolution import DeploymentCatalog
from gridcrew_domain import ActorType
from gridcrew_domain.assembly import AssetKind, AssetScope
from gridcrew_domain.registry import DeploymentBinding


class Authorization:
    def __init__(self, subject: AuthorizationSubject) -> None:
        self.subject = subject
        self.allowed = True
        self.requests: list[AuthorizationRequest] = []

    async def authorize(self, **kwargs: Any) -> tuple[ActorContext, AuthorizationDecision]:
        self.requests.append(kwargs["request"])
        s = self.subject
        return (
            ActorContext(
                s.principal_id,
                s.actor_type,
                s.authentication_method,
                s.tenant_id,
                uuid4(),
                correlation_id=s.correlation_id,
                trace_id=s.trace_id,
            ),
            AuthorizationDecision(self.allowed, ("software:1",), "software-decision"),
        )


class Store:
    def __init__(self) -> None:
        self.active = True
        self.reads: list[AssetScope] = []

    async def scope_is_active(self, scope: AssetScope) -> bool:
        self.reads.append(scope)
        return self.active


def fixture() -> tuple[RegistryService, AuthorizationSubject, Authorization, Store]:
    subject = AuthorizationSubject(
        uuid4(),
        ActorType.HUMAN,
        AuthenticationMethod.TRUSTED_SYSTEM,
        uuid4(),
        "software",
        "software",
        "a" * 32,
    )
    authorization, store = Authorization(subject), Store()
    bindings = tuple(
        DeploymentBinding(kind, f"software.{kind.value}.v1", "a" * 64, "b" * 64, "c" * 64)
        for kind in (AssetKind.SKILL, AssetKind.TOOL)
    )
    service = RegistryService(
        cast(AuthorizationService, authorization),
        cast(RegistryStore, store),
        DeploymentCatalog(bindings),
    )
    return service, subject, authorization, store


@pytest.mark.parametrize("level", ["tenant", "organization", "workspace"])
async def test_catalog_requires_manage_on_the_explicit_target_resource(level: str) -> None:
    service, subject, authorization, store = fixture()
    org = uuid4() if level != "tenant" else None
    workspace = uuid4() if level == "workspace" else None
    scope = AssetScope(subject.tenant_id, org, workspace)
    values = await service.authoring_bindings(subject, AssetKind.SKILL, scope)
    assert [value.kind for value in values] == [AssetKind.SKILL]
    request = authorization.requests[0]
    assert request.action == "skill:manage"
    assert request.resource_id == (workspace or org or subject.tenant_id)
    assert request.scope.tenant_id == scope.tenant_id
    assert request.scope.organization_id == org and request.scope.workspace_id == workspace
    assert store.reads == [scope]
    authorization.allowed = False
    with pytest.raises(AuthorizationDenied):
        await service.authoring_bindings(subject, AssetKind.SKILL, scope)
    assert len(authorization.requests) == 2


async def test_missing_or_foreign_target_scope_is_rejected_before_catalog_authentication() -> None:
    service, subject, authorization, store = fixture()
    with pytest.raises(ResourceNotFound):
        await service.authoring_bindings(subject, AssetKind.SKILL, AssetScope(uuid4()))
    assert not store.reads and not authorization.requests
    store.active = False
    with pytest.raises(ResourceNotFound):
        await service.authoring_bindings(subject, AssetKind.SKILL, AssetScope(subject.tenant_id))
    assert len(store.reads) == 1 and not authorization.requests
