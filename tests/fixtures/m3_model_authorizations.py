"""Actual IAM/selected checks and send evidence; SQL, IAM lookup, blob and native are ports."""

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    ActorContext,
    AuthorizationRequest,
    AuthorizationSnapshot,
    AuthorizationSubject,
    PolicyGrant,
    ResourceAttributes,
    ResourceScope,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.authorization import AuthenticationMethod
from gridcrew_application.policy import (
    AuthorizationReader,
    AuthorizationService,
    SecurityAuditWriter,
)
from gridcrew_contracts.gateways import ModelCallReceipt, ModelCallRequest
from gridcrew_domain import ActorType
from gridcrew_persistence.model_authorizations import SqlModelSendAuthorizations
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.selected_permissions import (
    require_current_action,
    require_selected_permissions,
)
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_evaluation_models import EvaluationModelFixture


class OriginalRights:
    def __init__(self, fixture: "AuthorizationModelFixture") -> None:
        self.f = fixture
        self.revoked = False
        self.membership = uuid4()
        self.policy = uuid4()
        self.actions: tuple[str, ...] = (
            "task:create",
            "model_policy:read",
            "model_input:export",
            "policy:read",
        )

    async def load(self, **kwargs: Any) -> AuthorizationSnapshot:
        context = ActorContext(
            kwargs["principal_id"],
            kwargs["actor_type"],
            kwargs["authentication_method"],
            kwargs["tenant_id"],
            self.membership,
            frozenset({self.f.task.organization_id}),
            frozenset({self.f.task.workspace_id}),
            correlation_id=kwargs["correlation_id"],
            trace_id=kwargs["trace_id"],
        )
        effect = "deny" if self.revoked else "allow"
        grant = PolicyGrant(
            self.policy,
            1,
            effect,
            self.actions,
            {"tenant": "actor"},
            1,
            policy_checksum(effect=effect, actions=self.actions, conditions={"tenant": "actor"}),
            ScopeType.TENANT,
        )
        return AuthorizationSnapshot(context, (grant,))

    async def record_denial(self, **kwargs: Any) -> None:
        self.f.audit.append(kwargs)


class AuthorizationModelFixture(EvaluationModelFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        self.task.requester_principal_id = self.collector.principal_id
        self.original_rights = OriginalRights(self)
        self.original_authorization = AuthorizationService(
            cast(AuthorizationReader, self.original_rights),
            cast(SecurityAuditWriter, self.original_rights),
        )
        actions = ("model_input:export",)
        # Selected policies have tenant scope; use the actual supported tenant condition.
        checksum = policy_checksum(effect="allow", actions=actions, conditions={"tenant": "actor"})
        self.selected = tuple(
            self.context.request.policy.model_copy(
                update={
                    "kind": "permission_policy",
                    "object_id": uuid4(),
                    "checksum": checksum,
                }
            )
            for _ in range(2)
        )

        async def permission(session: AsyncSession, tenant: UUID, ref: Any) -> Any:
            assert (
                session is cast(Any, self)
                and tenant == self.task.tenant_id
                and ref in self.selected
            )
            return SimpleNamespace(
                policy_id=ref.object_id,
                version=ref.version,
                effect="allow",
                actions=actions,
                conditions={"tenant": "actor"},
                schema_version=1,
                checksum=checksum,
            )

        monkeypatch.setattr("gridcrew_persistence.selected_permissions._permission", permission)

        async def audit(session: AsyncSession, **kwargs: Any) -> None:
            self.audit.append(kwargs)

        monkeypatch.setattr("gridcrew_persistence.model_authorizations.append_change", audit)
        self.authorizations = SqlModelSendAuthorizations(
            self.authorization,
            self.collector,
            self.blobs,
            environment="test",
            require_qualification=False,
        )
        self.journal = SqlModelCallJournal(
            cast(async_sessionmaker[AsyncSession], self),
            self,
            inputs=self.inputs,
            authorizations=self.authorizations,
        )
        self.omit_original_checks = False

    async def authorize(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        stage: str,
        receipt: ModelCallReceipt | None = None,
    ) -> BudgetGrant:
        grant = await super().authorize(session, request, stage, receipt)
        if stage != "send" or self.omit_original_checks:
            return grant
        scope = request.context.scope
        requester = AuthorizationSubject(
            self.task.requester_principal_id,
            ActorType.SERVICE,
            AuthenticationMethod.TRUSTED_SYSTEM,
            self.task.tenant_id,
            "original-test-lookup",
            "original-test",
            "original-test",
        )
        subject = replace(requester, principal_id=request.context.actor_principal_id)
        attrs = ResourceAttributes(self.task.owner_principal_id, "active")
        await require_current_action(
            self.original_authorization,
            requester,
            AuthorizationRequest(
                "task:create",
                "task",
                self.task.id,
                ResourceScope(scope.tenant_id, scope.organization_id, scope.workspace_id),
            ),
            attrs,
        )
        await require_current_action(
            self.original_authorization,
            subject,
            AuthorizationRequest(
                "model_policy:read",
                "model_policy",
                request.policy.object_id,
                ResourceScope(
                    scope.tenant_id,
                    request.policy.scope.organization_id,
                    request.policy.scope.workspace_id,
                ),
            ),
            attrs,
        )
        for ref in request.input_references:
            target = AuthorizationRequest(
                "model_input:export",
                "model_input",
                ref.artifact_id,
                ResourceScope(scope.tenant_id, scope.organization_id, scope.workspace_id),
            )
            for selected in self.selected:
                await require_selected_permissions(
                    session, self.original_authorization, subject, (selected,), target, attrs
                )
        return grant


async def authorization_model_fixture(
    monkeypatch: pytest.MonkeyPatch, *, primary: bool = True
) -> AuthorizationModelFixture:
    return cast(
        AuthorizationModelFixture,
        await AuthorizationModelFixture.create(monkeypatch, primary=primary),
    )
