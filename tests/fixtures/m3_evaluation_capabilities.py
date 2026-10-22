"""SQL/native/result metadata doubles over actual typed capability/source contracts."""

from dataclasses import replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from gridcrew_application import (
    AuthorizationSnapshot,
    AuthorizationSubject,
    PolicyGrant,
    ScopeType,
    policy_checksum,
)
from gridcrew_application.artifacts import (
    ArtifactObjectStore,
    ArtifactService,
    ArtifactStore,
    EvidenceRecord,
)
from gridcrew_application.authorization import ActorContext
from gridcrew_application.policy import (
    AuthorizationReader,
    AuthorizationService,
    SecurityAuditWriter,
)
from gridcrew_application.registry import RegistryService
from gridcrew_application.tasks import TaskRecord
from gridcrew_contracts.agent_evidence import AgentDecisionEvidenceDocument
from gridcrew_contracts.capability_results import CapabilityResultDocument
from gridcrew_contracts.document_transport import DocumentTransportDocument
from gridcrew_contracts.evaluation_decisions import (
    EvaluationCaseDecisionSources,
    HistoricalDecisionSource,
)
from gridcrew_contracts.evaluation_models import EvaluationCaseModelSources, HistoricalModelCall
from gridcrew_contracts.evaluation_native import (
    EvaluationCaseNativeSources,
    EvaluationNativeActivity,
    NativeCognitionFact,
    NativeStepFact,
)
from gridcrew_contracts.task_agent import (
    TaskAgentNativeAttempt,
    TaskAgentReceipt,
    TaskAgentStepRequest,
)
from gridcrew_domain.assembly import payload_checksum
from gridcrew_persistence.capability_attempt_models import SkillAttempt
from gridcrew_persistence.capability_models import SkillRun
from gridcrew_persistence.capability_result_models import SkillRunResult, ToolCallResult
from gridcrew_persistence.document_transport_models import DocumentTransportRecord
from gridcrew_persistence.evaluation_capability_sources import SqlEvaluationCapabilitySources
from gridcrew_persistence.models import ActivityOperation, ArtifactEvidenceLink, Evidence
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from tests.fixtures.m3_agent_evidence_store import AgentEvidenceFixture
from tests.fixtures.m3_capability_outputs import OutputFixture, output_fixture
from tests.fixtures.m3_capability_registrations import RegistrationFixture
from tests.fixtures.m3_evaluation_models import EvaluationModelFixture
from tests.fixtures.m3_model_call_inputs import inputs as base_inputs


class EvaluationCapabilityFixture:
    out: OutputFixture
    store: RegistrationFixture
    base: AgentEvidenceFixture
    rows: dict[type[Any], list[Any]]
    actor: ActorContext
    denied: set[str]
    queries: list[Any]
    on_read: Any
    evidence_reads: int
    row_reads: int
    native: EvaluationCaseNativeSources
    decisions: EvaluationCaseDecisionSources
    auth: AuthorizationService
    artifacts: ArtifactService
    reader: SqlEvaluationCapabilitySources
    task: TaskRecord
    task_reads: int

    @classmethod
    async def create(
        cls, monkeypatch: pytest.MonkeyPatch, *, document: bool = False
    ) -> "EvaluationCapabilityFixture":
        def evaluation_inputs():  # type: ignore[no-untyped-def]
            value = base_inputs()
            return value.model_copy(
                update={"context": value.context.model_copy(update={"purpose": "evaluation"})}
            )

        monkeypatch.setattr("tests.fixtures.m3_model_messages.inputs", evaluation_inputs)
        initialize = OutputFixture.__init__

        def init(out: OutputFixture, calls: Any) -> None:
            calls.f.f.chain.workflow_type = "DigitalEmployeeTaskWorkflow"
            calls.f.f.chain.task_queue = "gridcrew.execution.workflow.v1"
            initialize(out, calls)

        monkeypatch.setattr(OutputFixture, "__init__", init)
        f = cls()
        f.out = await output_fixture(monkeypatch, document=document)
        f.store, f.base = f.out.f.f, f.out.f.f.f
        f.rows, f.actor = f.store.rows, f.base.actor
        f.denied = set()
        f.queries = []
        f.on_read = None
        f.evidence_reads = 0
        f.row_reads = 0
        collector = f.base.collector.principal_id
        assert collector != f.base.original_actor.principal_id
        for row in (*f.rows.get(SkillRunResult, []), *f.rows.get(ToolCallResult, [])):
            doc = CapabilityResultDocument.model_validate(row.body).model_copy(
                update={"collector_principal_id": collector}
            )
            row.body, row.checksum, row.created_by = (
                doc.model_dump(mode="json"),
                payload_checksum(doc.model_dump(mode="json")),
                collector,
            )
            old = f.out.evidence[row.evidence_id]
            f.out.evidence[row.evidence_id] = replace(
                old, verification_details=row.body, checksum=row.checksum, actor_id=collector
            )
        for row in f.rows.get(DocumentTransportRecord, []):
            wire = DocumentTransportDocument.model_validate(row.body).model_copy(
                update={"collector_principal_id": collector}
            )
            row.body, row.checksum, row.created_by = (
                wire.model_dump(mode="json"),
                payload_checksum(wire.model_dump(mode="json")),
                collector,
            )
        # The output-history fixture intentionally used a common collector/executor.
        # These local metadata rows explicitly model the independent production shape.
        root = f.rows[SkillRun][0]
        request = TaskAgentStepRequest.model_validate(root.snapshot)
        result = f.out.result
        receipt = TaskAgentReceipt(
            execution_id=result.id,
            step_key=request.step.step_key,
            capability=request.step.capability,
            output=CapabilityResultDocument.model_validate(result.body).output,
            evidence_id=result.evidence_id,
            evidence_checksum=result.checksum,
            tool_operations=1,
        )
        now = datetime.now(UTC)
        template = SimpleNamespace(context=f.base.context, call=f.base.call, now=now)
        native = EvaluationModelFixture.native_source(
            cast(EvaluationModelFixture, template), f.base.receipts[-1].id
        )
        attempt = TaskAgentNativeAttempt.model_validate(f.rows[SkillAttempt][0].snapshot)
        run = native.runs[0]
        target = run.target.model_copy(
            update={
                "namespace": attempt.binding.namespace,
                "workflow_id": attempt.binding.workflow_id,
                "run_id": attempt.binding.run_id,
                "workflow_build_id": attempt.binding.workflow_build_id,
            }
        )
        cognition = run.activities[0].model_copy(
            update={
                "fact": NativeCognitionFact(
                    inputs=request.decision.inputs, result=request.decision.cognition
                )
            }
        )
        activity = EvaluationNativeActivity(
            scheduled_event_id=10,
            activity_id=attempt.activity_id,
            activity_type="gridcrew.task.agent.execute_step.v1",
            task_queue="gridcrew.execution.tool.v1",
            input_checksum="c" * 64,
            result_checksum="d" * 64,
            last_started_attempt=1,
            terminal_started_event_id=11,
            state="completed",
            failure_code=None,
            fact=NativeStepFact(request=request, result=receipt),
        )
        f.native = native.model_copy(
            update={
                "runs": (
                    run.model_copy(
                        update={
                            "target": target,
                            "activities": (cognition, activity),
                            "event_count": 20,
                        }
                    ),
                )
            }
        )
        candidate = request.decision.cognition.decision
        assert candidate is not None
        checked_doc = AgentDecisionEvidenceDocument.model_validate(
            f.base.evidence[candidate.evidence_id].verification_details
        )
        models = EvaluationCaseModelSources(
            run_id=native.run_id,
            run_checksum=native.run_checksum,
            round_number=1,
            case_id=native.case_id,
            task_id=native.task_id,
            native_source_checksum="e" * 64,
            calls=(
                HistoricalModelCall(
                    call_id=f.base.call.id,
                    operation_id=f.base.call.operation_id,
                    request_hash=f.base.call.request_hash,
                    inputs=request.decision.inputs,
                    budget_reservation_id=f.base.call.budget_reservation_id,
                    state="received",
                    attempts=(),
                ),
            ),
            unresolved_cognition=(),
        )
        from gridcrew_application.evaluation_model_sources import native_model_source_checksum

        models = models.model_copy(
            update={"native_source_checksum": native_model_source_checksum(f.native)}
        )
        f.decisions = EvaluationCaseDecisionSources(
            models=models,
            rechecker_checksum="f" * 64,
            repairs=(),
            decisions=(
                HistoricalDecisionSource(
                    reference=candidate,
                    attempt=1,
                    candidate_checksum=checked_doc.candidate_checksum,
                    recorded_checker_checksum=checked_doc.checker_checksum,
                    recorded_parsed_checksum=checked_doc.parsed_decision_checksum,
                    checked_at=checked_doc.checked_at,
                    recheck_result="checked_candidate",
                    recheck_reason=checked_doc.reason_code,
                    recheck_parsed_checksum=checked_doc.parsed_decision_checksum,
                    recheck_requires_approval=False,
                    planned_tool_operations=1,
                    disposition="execute",
                    selected_skill=f.base.d.skill,
                    agrees_with_recorded=True,
                ),
            ),
        )
        f.auth = AuthorizationService(cast(AuthorizationReader, f), cast(SecurityAuditWriter, f))
        c = request.decision.inputs.context
        assert c.scope.organization_id is not None and c.scope.workspace_id is not None
        f.task_reads = 0
        f.task = TaskRecord(
            id=c.owner_id,
            tenant_id=c.scope.tenant_id,
            business_key="synthetic-capability-source",
            organization_id=c.scope.organization_id,
            workspace_id=c.scope.workspace_id,
            requester_principal_id=f.actor.principal_id,
            owner_principal_id=f.base.task.owner_principal_id,
            employee_release_id=c.release.object_id,
            goal="合成能力来源核验",
            risk_level="low",
            input_manifest={},
            input_digest=c.input_digest,
            version=1,
            created_at=datetime.now(UTC),
            dispatch_id=uuid4(),
            dispatch_status="acknowledged",
            inputs=(),
            deliverables=(),
            execution=None,
        )
        f.artifacts = ArtifactService(
            f.auth,
            cast(ArtifactStore, f),
            cast(ArtifactObjectStore, object()),
            environment="test",
            max_upload_bytes=10485760,
        )
        f.reader = SqlEvaluationCapabilitySources(
            cast(async_sessionmaker[AsyncSession], f),
            f,
            f.auth,
            cast(RegistryService, f.base.d.registry),
            f.artifacts,
            f,
        )
        return f

    async def get_task(self, subject: AuthorizationSubject, identity: UUID) -> TaskRecord:
        assert (subject.tenant_id, identity) == (self.task.tenant_id, self.task.id)
        self.task_reads += 1
        if self.on_read is not None:
            self.on_read("task", self.task_reads)
        return self.task

    async def read(self, subject: object, source: object) -> EvaluationCaseDecisionSources:
        return self.decisions

    async def load(self, **kwargs: object) -> AuthorizationSnapshot:
        actions = tuple(
            a
            for a in (
                "task:read",
                "execution:read",
                "skill:read",
                "tool:read",
                "evidence:read",
                "artifact:read",
            )
            if a not in self.denied
        )
        grant = PolicyGrant(
            uuid4(),
            1,
            "allow",
            actions,
            {},
            1,
            policy_checksum(effect="allow", actions=actions, conditions={}),
            ScopeType.ORGANIZATION,
            organization_scope=frozenset({self.base.task.organization_id}),
            workspace_scope=frozenset({self.base.task.workspace_id}),
        )
        return AuthorizationSnapshot(self.actor, (grant,))

    async def write(self, **kwargs: object) -> None:
        pass

    async def record_denial(self, **kwargs: object) -> None:
        pass

    async def get_artifact(self, tenant: UUID, identity: UUID):  # type: ignore[no-untyped-def]
        return self.out.outputs[identity][0]

    async def list_versions(self, tenant: UUID, identity: UUID):  # type: ignore[no-untyped-def]
        return (self.out.outputs[identity][1],)

    async def get_evidence(self, tenant: UUID, identity: UUID) -> EvidenceRecord | None:
        self.evidence_reads += 1
        if self.on_read is not None:
            self.on_read("evidence", self.evidence_reads)
        return self.out.evidence.get(identity)

    def __call__(self):  # type: ignore[no-untyped-def]
        return self

    async def __aenter__(self):  # type: ignore[no-untyped-def]
        return self

    async def __aexit__(self, *_: object) -> None:
        pass

    async def scalars(self, query: Any):  # type: ignore[no-untyped-def]
        self.row_reads += 1
        self.queries.append(query)
        if self.on_read is not None:
            self.on_read("rows", self.row_reads)
        model = query.column_descriptions[0]["entity"]
        rows = list(self.rows.get(model, []))
        params = query.compile().params
        if model is ArtifactEvidenceLink:
            return [r for r in rows if r.id == params["id_1"]]
        if model is Evidence:
            rows = [
                r
                for r in rows
                if r.tenant_id == params["tenant_id_1"]
                and (
                    r.id in params["id_1"]
                    or (
                        r.source_kind in params["source_kind_1"]
                        and r.verification_details.get("task_id") == str(self.task.id)
                    )
                )
            ]
        # The actual SQL statement is retained for scope/order/bound assertions.
        return sorted(rows, key=lambda r: r.operation_id if model is ActivityOperation else r.id)

    async def get(self, model: type[Any], identity: tuple[UUID, UUID]):  # type: ignore[no-untyped-def]
        assert model is ActivityOperation
        return next(
            (r for r in self.rows.get(model, []) if (r.tenant_id, r.operation_id) == identity), None
        )
