"""Actual stored decision/plan/subject code; SQL/IAM/blob/native are explicit doubles."""

from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any, ClassVar, Literal, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    AuthorizationService,
    AuthorizationSnapshot,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.agent_decisions import CheckedAgentDecision, decision_identity
from gridcrew_application.model_call_identity import model_call_key, model_request_hash
from gridcrew_application.policy import Action
from gridcrew_contracts.assembly import AssetVersionContract
from gridcrew_contracts.gateways import ModelCallInputs, ModelCallRequest
from gridcrew_contracts.model_execution import ModelExecutionBinding, ModelExecutionProofRejected
from gridcrew_contracts.registry import RegistryGovernance
from gridcrew_contracts.task_agent import TaskAgentDecisionRequest, TaskAgentPlan
from gridcrew_contracts.task_agent_approval import Risk, TaskAgentApprovalOpenRequest
from gridcrew_contracts.task_agent_inputs import TaskAgentInputManifest
from gridcrew_domain.assembly import payload_checksum
from gridcrew_domain.registry import canonical_object
from gridcrew_persistence.models import (
    ActivityOperation,
    Approval,
    ApprovalDecision,
    ApprovalRound,
    InputRevision,
    Principal,
)
from gridcrew_persistence.task_agent_approval_opening import SqlTaskAgentApprovalPreparer
from gridcrew_persistence.task_agent_plans import SqlTaskAgentPlanReader
from gridcrew_temporal_workflows.constants import TASK_WORKFLOW_NAME, TASK_WORKFLOW_TASK_QUEUE
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_decisions import DecisionFixture
from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_task_plan import plan_request


class ControlIAM:
    """Explicit identity/grant rows consumed by the real policy evaluator."""

    def __init__(self, service: "ControlAuthorization") -> None:
        self.service = service
        self.policy_id = uuid4()
        self.denied_principals: set[UUID] = set()

    async def load(self, **kw: Any) -> AuthorizationSnapshot:
        f = self.service.f
        actor = replace(
            f.original_actor,
            principal_id=kw["principal_id"],
            actor_type=kw["actor_type"],
            authentication_method=kw["authentication_method"],
        )
        assert kw["tenant_id"] == actor.tenant_id
        actions = tuple(a.value for a in Action if a.value != self.service.denied_action)
        principal = f.principals.get(actor.principal_id)
        if actor.principal_id in self.denied_principals or (
            principal is not None and principal.status != "active"
        ):
            actions = ()
        grants = (
            (
                PolicyGrant(
                    self.policy_id,
                    1,
                    "allow",
                    actions,
                    {},
                    1,
                    policy_checksum(effect="allow", actions=actions, conditions={}),
                    ScopeType.TENANT,
                ),
            )
            if actions
            else ()
        )
        return AuthorizationSnapshot(
            replace(actor, policy_versions=tuple(g.reference for g in grants)),
            grants,
        )

    async def record_denial(self, **_: Any) -> None:
        pass


class ControlAuthorization(AuthorizationService):
    def __init__(self, f: "ApprovalSubjectFixture") -> None:
        self.f = f
        self.denied_action: str | None = None
        self.iam = ControlIAM(self)
        super().__init__(self.iam, self.iam)


class NativeSubjectProof:
    def __init__(self, f: "ApprovalSubjectFixture") -> None:
        self.f = f

    async def verify(
        self,
        binding: ModelExecutionBinding,
        request: TaskAgentDecisionRequest | TaskAgentApprovalOpenRequest,
    ) -> None:
        if isinstance(request, TaskAgentDecisionRequest):
            self.f.plan_native_calls += 1
            assert request == self.f.decision_request
            return
        assert request == self.f.request
        self.f.subject_native_calls += 1
        if self.f.subject_native_denied:
            raise ModelExecutionProofRejected("synthetic.approval.cancelled")
        assert binding.run_id == self.f.chain.current_run_id


class ApprovalSubjectFixture(AgentEvidenceFixture):
    purpose: ClassVar[Literal["sandbox", "evaluation"]] = "sandbox"
    manifest: TaskAgentInputManifest
    principals: dict[UUID, Principal]
    subject_operations: dict[UUID, ActivityOperation]
    decision_request: TaskAgentDecisionRequest
    request: TaskAgentApprovalOpenRequest
    control_authorization: ControlAuthorization
    plan_reader: SqlTaskAgentPlanReader
    subject_preparer: SqlTaskAgentApprovalPreparer
    subject_native_calls: int
    plan_native_calls: int
    subject_native_denied: bool
    probe_checked_plan: tuple[TaskAgentPlan, CheckedAgentDecision]
    native_subject_proof: NativeSubjectProof

    @classmethod
    async def create(
        cls,
        monkeypatch: pytest.MonkeyPatch,
        dependency_risk: Risk | None = None,
        *,
        automatic_seconds: int | None = None,
        with_escalation: bool = True,
    ) -> "ApprovalSubjectFixture":
        d = DecisionFixture()
        if dependency_risk is not None:
            previous = d.records[d.tool.object_id]
            rule = RegistryGovernance.model_validate_json(previous.definition.details_json)
            tool = d.finish_version(
                previous.reference,
                replace(
                    previous.definition,
                    details_json=canonical_object(
                        rule.model_copy(update={"risk_level": dependency_risk}).model_dump(
                            mode="json"
                        )
                    ),
                ),
            )
            old_skill = d.records[d.skill.object_id]
            skill = d.finish_version(
                old_skill.reference,
                replace(old_skill.definition, dependencies=(tool.descriptor(),)),
            )
            d.records[tool.reference.object_id], d.records[skill.reference.object_id] = tool, skill
            d.tool = AssetVersionContract.model_validate(tool.reference.to_payload())
            d.skill = AssetVersionContract.model_validate(skill.reference.to_payload())
            d.m.body["content"]["skills"] = [skill.descriptor().to_payload()]
            for node in d.m.body["dependency_manifest"]["nodes"]:
                ref = node["descriptor"]["reference"]
                if ref["object_id"] == str(d.skill.object_id):
                    node.update(
                        descriptor=skill.descriptor().to_payload(),
                        dependencies=[tool.descriptor().to_payload()],
                    )
                elif ref["object_id"] == str(d.tool.object_id):
                    node.update(descriptor=tool.descriptor().to_payload(), dependencies=[])
            d.decision["selected_skill"] = d.skill.model_dump(mode="json")
            d.decision["plan"][0]["capability"] = d.skill.model_dump(mode="json")
            d.decision["disposition"] = "request_approval"
        d.m.body["workflow"].update(
            type=TASK_WORKFLOW_NAME, build_id="gridcrew-m2-file-verifier-v1"
        )
        d.rebind()
        c = d.m.request.context
        approver, requester, escalation = uuid4(), uuid4(), uuid4()
        manifest = TaskAgentInputManifest(
            purpose=cls.purpose,
            employee_id=d.m.release.employee_id,
            execution_principal_id=c.actor_principal_id,
            evaluation_context_id=uuid4(),
            goal_input=d.m.references[0],
            sources=d.m.references[1:],
            require_approval=True,
            approver_principal_id=approver,
            escalation_principal_id=escalation if with_escalation else None,
        )
        inputs = ModelCallInputs.model_validate(
            {
                **d.m.request.model_dump(
                    exclude={"call_key", "request_hash", "budget_reservation_id"}
                ),
                "operation": "plan",
                **(
                    {"deadline": datetime.now(UTC) + timedelta(seconds=automatic_seconds)}
                    if automatic_seconds is not None
                    else {}
                ),
                "context": {
                    **c.model_dump(),
                    "purpose": cls.purpose,
                    "input_digest": payload_checksum(manifest.model_dump(mode="json")),
                    "logical_step": "initial-plan",
                },
            }
        )
        old = d.m.request
        d.m.request = ModelCallRequest(
            **inputs.model_dump(),
            call_key=model_call_key(inputs),
            request_hash=model_request_hash(inputs),
            budget_reservation_id=old.budget_reservation_id,
        )
        d.decision["identity"] = decision_identity(inputs).model_dump(mode="json")
        self = cls(monkeypatch, d)
        self.manifest = manifest
        self.task.input_manifest, self.task.input_digest = (
            manifest.model_dump(mode="json"),
            inputs.context.input_digest,
        )
        self.task.requester_principal_id, self.task.owner_principal_id = requester, requester
        self.task.risk_level = "low"
        self.principals = {
            identity: Principal(id=identity, actor_type=kind, status="active")
            for identity, kind in (
                (requester, "human"),
                (approver, "human"),
                (escalation, "human"),
                (c.actor_principal_id, "service"),
            )
        }
        self.subject_operations = {}
        self.chain.workflow_type, self.chain.task_queue, self.chain.worker_build_id = (
            TASK_WORKFLOW_NAME,
            TASK_WORKFLOW_TASK_QUEUE,
            "gridcrew-m2-file-verifier-v1",
        )
        self.run.worker_build_id = self.chain.worker_build_id
        receipt = await self.capture_receipt()
        record = await self.producer.record(self.prepared.request, self.call.id, receipt)
        self.decision_request = plan_request(inputs, record.evidence, self.call.request_hash)
        self.plan_native_calls, self.subject_native_calls = 0, 0
        self.subject_native_denied = False
        self.control_authorization = ControlAuthorization(self)
        self.request = TaskAgentApprovalOpenRequest(
            decision=self.decision_request,
            plan_checksum="a" * 64,
            round=1,
            approver_principal_id=approver,
            escalation_principal_id=escalation if with_escalation else None,
            deadline_at=datetime.now(UTC) + timedelta(hours=23),
            correlation_id="synthetic-approval",
            trace_id="a" * 32,
        )
        self.native_subject_proof = NativeSubjectProof(self)
        self.plan_reader = SqlTaskAgentPlanReader(
            cast(async_sessionmaker[AsyncSession], self), self.producer, self.native_subject_proof
        )
        plan = await self.plan_reader.read(self.decision_request)
        self.request = self.request.model_copy(
            update={"plan_checksum": payload_checksum(plan.model_dump(mode="json"))}
        )
        self.subject_preparer = SqlTaskAgentApprovalPreparer(
            cast(async_sessionmaker[AsyncSession], self),
            self.plan_reader,
            self.native_subject_proof,
            cast(AuthorizationService, self.control_authorization),
            self.d.checker._registry,
        )
        self.subject_native_calls = 0
        return self

    async def scalar(self, query: Any) -> Any:
        cls = query.column_descriptions[0].get("entity")
        if cls is ActivityOperation:
            identity = query.compile().params.get("operation_id_1")
            if identity is not None and identity != self.operation.operation_id:
                return self.subject_operations.get(identity)
        if cls is Principal:
            return self.principals.get(query.compile().params["id_1"])
        if cls in {InputRevision, Approval, ApprovalDecision, ApprovalRound}:
            return None
        return await super().scalar(query)

    async def get(self, cls: type[Any], identity: Any) -> Any:
        if cls is ActivityOperation and identity[1] != self.operation.operation_id:
            return self.subject_operations.get(identity[1])
        return await super().get(cls, identity)

    def add(self, row: Any) -> None:
        if isinstance(row, ActivityOperation):
            self.subject_operations[row.operation_id] = row
        else:
            super().add(row)

    @asynccontextmanager
    async def begin(self):  # type: ignore[no-untyped-def]
        before = dict(getattr(self, "subject_operations", {})), list(self.usage_events)
        try:
            yield self
        except BaseException:
            self.subject_operations, self.usage_events = before
            raise
