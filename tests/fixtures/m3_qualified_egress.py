"""Real export/revision/IAM/capture/send algorithms; budget/native/SQL/blob are explicit ports."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, cast
from uuid import uuid4

import pytest
from gridcrew_application import AuthorizationRequest, ResourceAttributes, ResourceScope
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.model_egress_capture import record_model_policy
from gridcrew_contracts.employee_assembly import AssembledReleaseSnapshot
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallReceipt, ModelCallRequest
from gridcrew_contracts.model_sending import ModelAttemptClaim
from gridcrew_contracts.runtime_policies import ModelPolicyDefinition, RuntimePolicySnapshot
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.model_authorizations import SqlModelSendAuthorizations
from gridcrew_persistence.model_budget import BudgetGrant
from gridcrew_persistence.model_calls import SqlModelCallJournal
from gridcrew_persistence.model_input_exports import SqlModelInputExportProof
from gridcrew_persistence.models import Principal
from gridcrew_persistence.selected_permissions import require_current_action
from gridcrew_persistence.task_input_revisions import SqlTaskInputRevisionReader
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_model_authorizations import AuthorizationModelFixture
from tests.fixtures.m3_model_export_store import ExportPolicyFixture
from tests.fixtures.m3_model_input_store import InputStoreFixture
from tests.fixtures.m3_model_sending import software_native_window


class QualifiedExportSession:
    def __init__(self, f: ExportPolicyFixture) -> None:
        self.f = f

    async def scalar(self, query: Any) -> Any:
        entity = query.column_descriptions[0]["entity"]
        if entity is Principal:
            return Principal(id=self.f.subject.principal_id, actor_type="service", status="active")
        return await self.f.scalar(query)

    async def scalars(self, query: Any) -> Any:
        return SimpleNamespace(all=lambda: [])


class QualifiedEgressFixture(AuthorizationModelFixture):
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        super().__init__(monkeypatch)
        x = self.export_store = ExportPolicyFixture(case_input=True)
        release = cast(dict[str, Any], dict(x.release.snapshot))
        ref = release["content"]["model_policy"]
        self.model_policy = RuntimePolicySnapshot.model_validate(
            {
                "kind": "model_policy",
                "object_id": ref["object_id"],
                "version": ref["version"],
                "scope": ref["scope"],
                "definition": ModelPolicyDefinition(
                    name="software fixed model policy"
                ).model_dump(),
            }
        )
        ref["checksum"] = payload_checksum(self.model_policy.model_dump(mode="json"))
        for node in release["dependency_manifest"]["nodes"]:
            if node["descriptor"]["reference"]["kind"] == "model_policy":
                node["descriptor"]["reference"] = ref
        release["dependency_checksum"] = payload_checksum(release["dependency_manifest"])
        parsed = AssembledReleaseSnapshot.model_validate(release)
        x.release.snapshot = parsed.model_dump(mode="json")
        x.release.checksum = payload_checksum(x.release.snapshot)
        self.task = x.task
        self.task.requester_principal_id = self.collector.principal_id
        manifest = TaskAgentInputManifest(
            purpose="evaluation",
            employee_id=parsed.employee_id,
            execution_principal_id=x.subject.principal_id,
            evaluation_context_id=uuid4(),
            goal_input=x.reference,
            sources=(),
        )
        self.task.input_manifest = manifest.model_dump(mode="json")
        self.task.input_digest = payload_checksum(self.task.input_manifest)
        c = x.request.context.model_copy(
            update={
                "purpose": "evaluation",
                "input_digest": self.task.input_digest,
                "release": x.request.context.release.model_copy(
                    update={"checksum": x.release.checksum}
                ),
            }
        )
        semantic = ModelCallInputs.model_validate(
            {
                **{
                    k: v
                    for k, v in x.request.model_dump().items()
                    if k in ModelCallInputs.model_fields
                },
                "context": c,
                "deadline": datetime.now(UTC) + timedelta(seconds=300),
                "policy": parsed.content.model_policy,
            }
        )
        request = ModelCallRequest(
            **semantic.model_dump(),
            call_key=model_call_key(semantic),
            request_hash=model_request_hash(semantic),
            budget_reservation_id=x.request.budget_reservation_id,
        )
        x.request = request
        self.context = self.context.model_copy(
            update={
                "request": request,
                "send": self.context.send.model_copy(
                    update={"tenant_id": c.scope.tenant_id, "request_hash": request.request_hash}
                ),
            }
        )
        self.actor = replace(
            self.actor,
            tenant_id=c.scope.tenant_id,
            organization_scope=frozenset({x.organization}),
            workspace_scope=frozenset({x.workspace_id}),
        )
        self.collector = replace(self.collector, tenant_id=c.scope.tenant_id)
        self.policy = replace(self.policy, workspace_scope=frozenset({x.workspace_id}))
        self.grants = (self.policy,)
        self.call.tenant_id = self.attempt.tenant_id = self.reservation.tenant_id = (
            c.scope.tenant_id
        )
        self.attempt.owner_principal_id = c.actor_principal_id
        self.call.deadline = request.deadline
        self.reservation.id = request.budget_reservation_id
        self.call.budget_reservation_id = request.budget_reservation_id
        for account in self.accounts:
            account.tenant_id = c.scope.tenant_id
        self.claim = ModelAttemptClaim(
            c.scope.tenant_id,
            self.call.id,
            1,
            1,
            self.attempt.claim_handle,
            self.attempt.lease_until,
        )
        self.grant = replace(
            self.grant,
            context=replace(
                self.grant.context, tenant_id=c.scope.tenant_id, principal_id=c.actor_principal_id
            ),
            organization_id=x.organization,
            workspace_id=x.workspace_id,
            native_send_window=software_native_window(request),
        )
        self.inputs._collector = self.collector
        self.proof._collector = self.collector
        self.original_rights.actions = (*self.original_rights.actions, "task:read")
        self.export_session = QualifiedExportSession(x)
        self.export_proof = SqlModelInputExportProof(
            self.original_authorization, cast(Any, x), cast(Any, x), cast(Any, x), cast(Any, x)
        )
        self.live_revisions = SqlTaskInputRevisionReader(
            self.original_authorization, cast(Any, None), self.export_proof
        )

        async def permission(session: AsyncSession, tenant: Any, reference: Any) -> Any:
            row = x.permission_row
            assert reference == x.permission
            return SimpleNamespace(
                policy_id=row.policy_id,
                version=row.version,
                effect=row.effect,
                actions=tuple(row.actions),
                conditions=row.conditions,
                schema_version=row.schema_version,
                checksum=row.checksum,
            )

        monkeypatch.setattr("gridcrew_persistence.selected_permissions._permission", permission)
        self.authorizations = SqlModelSendAuthorizations(
            self.authorization, self.collector, self.blobs, environment="test"
        )
        self.journal = SqlModelCallJournal(
            cast(async_sessionmaker[AsyncSession], self),
            self,
            inputs=self.inputs,
            authorizations=self.authorizations,
        )

    async def authorize(
        self,
        session: AsyncSession,
        request: ModelCallRequest,
        stage: str,
        receipt: ModelCallReceipt | None = None,
    ) -> BudgetGrant:
        grant = await InputStoreFixture.authorize(self, session, request, stage, receipt)
        if stage != "send":
            return grant
        c = request.context
        requester = replace(self.collector, principal_id=self.task.requester_principal_id)
        actor = replace(requester, principal_id=c.actor_principal_id)
        await require_current_action(
            self.original_authorization,
            requester,
            AuthorizationRequest(
                "task:create",
                "task",
                self.task.id,
                ResourceScope(c.scope.tenant_id, c.scope.organization_id, c.scope.workspace_id),
            ),
            ResourceAttributes(self.task.owner_principal_id),
        )
        await require_current_action(
            self.original_authorization,
            actor,
            AuthorizationRequest(
                "model_policy:read",
                "model_policy",
                request.policy.object_id,
                ResourceScope(
                    c.scope.tenant_id,
                    request.policy.scope.organization_id,
                    request.policy.scope.workspace_id,
                ),
            ),
            ResourceAttributes(self.task.owner_principal_id, "active"),
        )
        # Explicit model-policy lookup port; actual SQL budget admission has the same capture hook.
        record_model_policy(request.request_hash, self.model_policy, "active")
        for reference in request.input_references:
            await self.export_proof.verify_export(
                cast(AsyncSession, self.export_session),
                actor,
                request,
                reference,
                self.export_store.source,
            )
        await self.live_revisions.read(cast(AsyncSession, self.export_session), actor, request)
        return grant


async def qualified_egress_fixture(
    monkeypatch: pytest.MonkeyPatch, *, primary: bool = True
) -> QualifiedEgressFixture:
    return cast(
        QualifiedEgressFixture, await QualifiedEgressFixture.create(monkeypatch, primary=primary)
    )
